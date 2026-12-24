"""Course Mock Mail only. Writes share the caller's locked transaction."""
from contextlib import closing
from datetime import datetime, timedelta
import os
from uuid import uuid4
from zoneinfo import ZoneInfo

from db_backend import connect, lock_write

TABLES = {
    "notifications": "id, event_key, kind, recipient, body, created, status, attempted, failure",
    "mail_attempts": "id, mail_id, actor, stamp, result, failure",
}


def init_mail(db):
    db.execute("""CREATE TABLE IF NOT EXISTS notifications (
        id TEXT PRIMARY KEY, event_key TEXT NOT NULL, kind TEXT NOT NULL,
        recipient TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL,
        status TEXT NOT NULL, attempted TEXT, failure TEXT,
        UNIQUE(event_key, kind, recipient))""")
    db.execute("""CREATE TABLE IF NOT EXISTS staff_reads (
        staff TEXT NOT NULL, mail_id TEXT NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
        PRIMARY KEY(staff, mail_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS notification_reads (
        mail_id TEXT PRIMARY KEY REFERENCES notifications(id) ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS mail_attempts (
        id TEXT PRIMARY KEY, mail_id TEXT NOT NULL REFERENCES notifications(id),
        actor TEXT NOT NULL, stamp TEXT NOT NULL, result TEXT NOT NULL, failure TEXT)""")


def stamp():
    return datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None).isoformat()


def attempt(db, key, actor):
    if not db.execute("SELECT 1 FROM notifications WHERE id=? AND status <> '成功'",
                      (key,)).fetchone():
        return "找不到可寄送的通知，或已寄送成功。"
    now = stamp()
    failed = os.getenv("MOCK_MAIL_MODE") == "fail"
    status = "失敗" if failed else "成功"
    reason = "模擬郵件服務暫時無法使用" if failed else None
    db.execute("UPDATE notifications SET status=?, attempted=?, failure=? WHERE id=?",
               (status, now, reason, key))
    db.execute("INSERT INTO mail_attempts VALUES (?, ?, ?, ?, ?, ?)",
               (uuid4().hex, key, actor, now, status, reason))
    return reason or "模擬寄送成功。"


def notify(db, event, kind, recipient, body):
    key = uuid4().hex
    inserted = db.execute("""INSERT INTO notifications
        (id,event_key,kind,recipient,body,created,status)
        VALUES (?,?,?,?,?,?,'待寄送') ON CONFLICT DO NOTHING RETURNING id""",
        (key, event, kind, recipient, body, stamp())).fetchone()
    if inserted and os.getenv("MOCK_MAIL_MODE") != "pending":
        attempt(db, key, "系統")


def booking_notice(db, key, kind):
    user, room, day, start, end = db.execute("""SELECT username,room,slot_date,start_time,end_time
        FROM reservations WHERE id=?""", (key,)).fetchone()
    event = f"booking:{key}"
    if kind == "預約修改":
        event += ":" + uuid4().hex
    recipients = {user}

    for row in db.execute("""
        SELECT username FROM reservation_members
        WHERE reservation_id = ?
    """, (key,)).fetchall():
        recipients.add(row[0])

    for recipient in recipients:
        notify(
            db, event, kind, recipient,
            f"預約 #{key} · {room} · {day} {start}–{end} · {kind}"
        )


def reminders(db, rows, day, now, mode):
    if mode not in ("start", "end"):
        return rows
    visible = []
    for row in rows:
        if row["cancelled_at"] or row["outcome"]:
            continue
        start = datetime.fromisoformat(day + "T" + row["start_time"])
        end = datetime.fromisoformat(day + "T" + row["end_time"])
        if mode == "start" and now < start and not row["checked_at"]:
            kind, due = "即將開始", start - now <= timedelta(minutes=30)
        elif mode == "end" and start <= now < end:
            kind, due = "即將結束", end - now <= timedelta(minutes=10)
        else:
            continue
        visible.append(row)
        if due:
            notify(db, f"booking:{row['id']}", kind, row["username"],
                   f"{row['room']} · {day} {row['start_time']}–{row['end_time']} · {kind}")
    return visible


def inbox(path, user, staff=None, *, with_invites=False):
    with closing(connect(path, named=True)) as db:
        if staff:
            return db.execute("""SELECT n.*, r.mail_id AS seen FROM notifications n
                LEFT JOIN staff_reads r ON r.mail_id=n.id AND r.staff=?
                ORDER BY n.created DESC""", (staff,)).fetchall()
        if with_invites and user is not None:
            return db.execute("""
                SELECT n.*, r.mail_id AS seen,
                       m.request_id AS invitation_id,
                       m.status AS member_status,
                       CASE
                           WHEN i.status = 'pending'
                            AND (i.slot_date || 'T' || i.start_time) <= ?
                           THEN 'expired'
                           ELSE i.status
                       END AS invitation_status
                FROM notifications n
                LEFT JOIN notification_reads r
                    ON r.mail_id = n.id
                LEFT JOIN invitation_requests i
                    ON n.kind = '多人預約邀請'
                   AND n.event_key = ('invitation:' || i.id)
                LEFT JOIN invitation_members m
                    ON m.request_id = i.id
                   AND m.username = n.recipient
                WHERE n.recipient = ?
                ORDER BY n.created DESC
            """, (stamp(), user)).fetchall()

        sql = "SELECT * FROM notifications"
        if user is not None:
            sql = """SELECT n.*, r.mail_id AS seen FROM notifications n
                     LEFT JOIN notification_reads r ON r.mail_id=n.id WHERE n.recipient=?"""
        return db.execute(sql + " ORDER BY created DESC", (user,) if user is not None else ()).fetchall()


def retry(path, key, actor):
    with closing(connect(path)) as db, db:
        lock_write(db)
        return attempt(db, key, actor)


def unread_count(path, user, seen=()):
    with closing(connect(path)) as db, db:
        for key in seen:
            db.execute("""INSERT INTO notification_reads (mail_id)
                SELECT id FROM notifications WHERE recipient=? AND status='成功' AND id=?
                ON CONFLICT DO NOTHING""", (user, key))
        return db.execute("""SELECT COUNT(*) FROM notifications n
            LEFT JOIN notification_reads r ON r.mail_id=n.id
            WHERE n.recipient=? AND n.status='成功' AND r.mail_id IS NULL""",
            (user,)).fetchone()[0]


def staff_count(path, user, seen=()):
    with closing(connect(path)) as db, db:
        if seen:
            db.executemany("""INSERT INTO staff_reads (staff, mail_id)
                SELECT ?, id FROM notifications WHERE id=? ON CONFLICT DO NOTHING""",
                [(user, key) for key in seen])
        return db.execute("""SELECT COUNT(*) FROM notifications n
            LEFT JOIN staff_reads r ON r.mail_id=n.id AND r.staff=?
            WHERE r.mail_id IS NULL""", (user,)).fetchone()[0]
