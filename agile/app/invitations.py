from contextlib import closing
from datetime import datetime
from uuid import uuid4

from db_backend import connect, lock_write
from notifications import notify
from student_identity import resolve_student


def members_for(db, key):
    return [
        row[0] for row in db.execute("""
            SELECT username
            FROM invitation_members
            WHERE request_id = ?
            ORDER BY username
        """, (key,)).fetchall()
    ]


def capacity_error(db, room, members):
    profile = db.execute("""
        SELECT capacity FROM room_profiles
        WHERE room = ?
    """, (room,)).fetchone()

    if not profile or len(members) + 1 > profile[0]:
        return "討論室容量不足或尚未設定容量。"

    for member in members:
        if not db.execute("""
            SELECT username FROM users
            WHERE username = ? AND role = 'student'
        """, (member,)).fetchone():
            return "受邀學生帳號無效。"

    return None


def close_request(db, key, owner, now, reason,
                  kind="邀請取消"):

    db.execute("""
        UPDATE invitation_requests
        SET status = 'cancelled',
            updated_at = ?, reason = ?
        WHERE id = ? AND status = 'pending'
    """, (now.isoformat(), reason, key))

    db.execute("""
        UPDATE invitation_members
        SET status = 'closed', responded_at = ?
        WHERE request_id = ? AND status = 'pending'
    """, (now.isoformat(), key))

    for recipient in {owner, *members_for(db, key)}:
        notify(
            db, f"invitation:{key}", kind,
            recipient, reason
        )



def expire_invitations(db_path, username, *, now=None):
    from weekly_schedule import local_now

    now = now or local_now()

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        rows = db.execute("""
            SELECT id, username
            FROM invitation_requests
            WHERE status = 'pending'
              AND (slot_date || 'T' || start_time) <= ?
              AND (
                  username = ?
                  OR id IN (
                      SELECT request_id
                      FROM invitation_members
                      WHERE username = ?
                  )
              )
        """, (
            now.isoformat(), username, username
        )).fetchall()

        for key, owner in rows:
            close_request(
                db, key, owner, now,
                "邀請已逾期。"
            )


def create_invitation(
    db_path, username, room, day, start, end,
    identifiers, allow_waitlist=False, *, now=None
):
    from weekly_schedule import local_now, reservation_error

    now = now or local_now()
    key = uuid4().hex

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        owner = db.execute("""
            SELECT username FROM users
            WHERE username = ? AND role = 'student'
        """, (username,)).fetchone()

        if not owner:
            return None, "只有學生可以發送邀請。"

        members = []

        for identifier in identifiers:
            member = resolve_student(db, identifier)

            if not member:
                return None, "找不到受邀學生。"

            if member == username:
                return None, "不可邀請自己。"

            if member in members:
                return None, "不可重複邀請相同學生。"

            members.append(member)

        if not members:
            return None, "請至少邀請一位學生。"

        error = reservation_error(
            db, username,
            (room, day, start, end),
            now, pending=True
        )

        if not error:
            error = capacity_error(db, room, members)

        if error:
            return None, error

        db.execute("""
            INSERT INTO invitation_requests (
                id, username, room, slot_date,
                start_time, end_time,
                allow_waitlist, status,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?,
                    'pending', ?, ?)
        """, (
            key, username, room, day, start, end,
            int(allow_waitlist),
            now.isoformat(), now.isoformat()
        ))

        for member in members:
            db.execute("""
                INSERT INTO invitation_members (
                    request_id, username, status
                )
                VALUES (?, ?, 'pending')
            """, (key, member))

            notify(
                db, f"invitation:{key}", "多人預約邀請",
                member,
                f"{username} 邀請你使用 {room} "
                f"· {day} {start}–{end}"
            )

    return key, None


def confirm_invitation(db, key, booking, now):
    from weekly_schedule import reservation_error
    from group_booking import expire_waitlist

    owner, room, day, start, end, allow = booking[:6]
    members = members_for(db, key)
    target = (room, day, start, end)

    error = capacity_error(db, room, members)

    if not error:
        error = reservation_error(
            db, owner, target,
            now, ignore_occupied=True
        )

    if error:
        close_request(db, key, owner, now, error)
        return "cancelled"

    conflict = reservation_error(
        db, owner, target, now
    )

    if conflict:
        if allow and not reservation_error(
            db, owner, target, now, waitlist=True
        ):
            waitlist_id = uuid4().hex

            expire_waitlist(db, now, room=room)

            inserted = db.execute("""
                INSERT INTO waitlist_entries (
                    id, username, room, slot_date,
                    start_time, end_time, status,
                    joined_at, updated_at, request_id
                )
                VALUES (?, ?, ?, ?, ?, ?,
                        'waiting', ?, ?, ?)
                ON CONFLICT DO NOTHING
                RETURNING id
            """, (
                waitlist_id, owner, room, day,
                start, end, now.isoformat(),
                now.isoformat(), key
            )).fetchone()

            if inserted:
                for member in members:
                    db.execute("""
                        INSERT INTO waitlist_members (
                            waitlist_id, username
                        ) VALUES (?, ?)
                    """, (waitlist_id, member))

                close_request(
                    db, key, owner, now,
                    "全員接受，因房間衝突轉為候補。",
                    kind="邀請轉候補"
                )

                return "waiting"

        close_request(
            db, key, owner, now, conflict
        )
        return "cancelled"

    reservation_id = db.execute("""
        INSERT INTO reservations (
            room, slot_date, start_time,
            end_time, username
        )
        VALUES (?, ?, ?, ?, ?)
        RETURNING id
    """, (
        room, day, start, end, owner
    )).fetchone()[0]

    for member in members:
        db.execute("""
            INSERT INTO reservation_members (
                reservation_id, username
            )
            VALUES (?, ?)
        """, (reservation_id, member))

    db.execute("""
        UPDATE invitation_requests
        SET status = 'confirmed',
            reservation_id = ?,
            updated_at = ?
        WHERE id = ?
    """, (
        reservation_id, now.isoformat(), key
    ))

    for recipient in {owner, *members}:
        notify(
            db,
            f"booking:{reservation_id}",
            "預約成立",
            recipient,
            f"{room} · {day} {start}–{end} 多人預約成立"
        )

    return "confirmed"


def respond_invitation(
    db_path, key, username, accept, *, now=None
):
    from weekly_schedule import local_now

    now = now or local_now()

    if not isinstance(accept, bool):
        return None, "無效回覆。"

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        booking = db.execute("""
            SELECT username, room, slot_date,
                   start_time, end_time,
                   allow_waitlist, status
            FROM invitation_requests
            WHERE id = ?
        """, (key,)).fetchone()

        member = db.execute("""
            SELECT status FROM invitation_members
            WHERE request_id = ? AND username = ?
        """, (key, username)).fetchone()

        if not booking or not member:
            return None, "無權回覆此邀請。"

        if booking[6] != "pending":
            return None, "此邀請已結束。"

        start_at = datetime.fromisoformat(
            f"{booking[2]}T{booking[3]}"
        )

        if now >= start_at:
            close_request(
                db, key, booking[0], now,
                "邀請已超過開始時間。"
            )
            return None, "邀請已逾期。"

        if member[0] != "pending":
            return None, "你已經回覆過邀請。"

        status = "accepted" if accept else "rejected"

        db.execute("""
            UPDATE invitation_members
            SET status = ?, responded_at = ?
            WHERE request_id = ? AND username = ?
        """, (
            status, now.isoformat(), key, username
        ))

        if not accept:
            close_request(
                db, key, booking[0], now,
                f"{username} 拒絕邀請。"
            )
            return "cancelled", None

        pending = db.execute("""
            SELECT 1 FROM invitation_members
            WHERE request_id = ?
              AND status <> 'accepted'
            LIMIT 1
        """, (key,)).fetchone()

        if pending:
            return "pending", None

        result = confirm_invitation(
            db, key, booking, now
        )

    return result, None


def cancel_invitation(db_path, key, username, *, now=None):
    from weekly_schedule import local_now

    now = now or local_now()

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        row = db.execute("""
            SELECT username, status, slot_date, start_time
            FROM invitation_requests
            WHERE id = ?
        """, (key,)).fetchone()

        if not row or row[0] != username:
            return "無權取消此邀請。"

        if row[1] != "pending":
            return "此邀請已結束。"

        if now >= datetime.fromisoformat(
            f"{row[2]}T{row[3]}"
        ):
            close_request(
                db, key, username, now,
                "邀請已逾期。"
            )
            return "邀請已逾期。"

        close_request(
            db, key, username, now,
            "預約者主動取消邀請。"
        )

    return None