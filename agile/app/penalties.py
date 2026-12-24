from notifications import notify
"""F07. All ledger writes share the booking transaction and its write lock."""
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta
import re
from db_backend import connect, lock_write

WEEK = timedelta(days=7)
TABLES = {
    "point_events": "username, seq, stamp, kind, actor, reason, prior, delta, balance, suspended_until, booking_id, notice_status",
    "point_units": "username, seq, unit_no, earned_at",
}


def init_points(db):
    db.execute("""CREATE TABLE IF NOT EXISTS point_events (
        username TEXT NOT NULL, seq INTEGER NOT NULL, stamp TEXT NOT NULL,
        kind TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
        prior INTEGER NOT NULL, delta INTEGER NOT NULL, balance INTEGER NOT NULL CHECK(balance>=0),
        suspended_until TEXT, booking_id INTEGER UNIQUE REFERENCES no_show_points(booking_id),
        notice_status TEXT NOT NULL, PRIMARY KEY(username,seq)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS point_units (
        username TEXT NOT NULL, seq INTEGER NOT NULL, unit_no INTEGER NOT NULL,
        earned_at TEXT NOT NULL, PRIMARY KEY(username,seq,unit_no),
        FOREIGN KEY(username,seq) REFERENCES point_events(username,seq)
    )""")


def rows(db, sql, args):
    for row in db.execute(sql, args).fetchall():
        yield tuple(row.values()) if isinstance(row, dict) else tuple(row)


class Ledger:
    def __init__(self, db, user):
        self.db, self.user = db, user
        self.active = deque()
        self.last = self.until = None
        self.seq = 0
        for seq, stamp, kind, delta, until in rows(db, """
                SELECT seq, stamp, kind, delta, suspended_until FROM point_events
                WHERE username=? ORDER BY seq""", (user,)):
            self.seq = seq
            self.until = datetime.fromisoformat(until) if until else None
            self.apply(datetime.fromisoformat(stamp), kind, delta)

    def apply(self, when, kind, delta):
        if delta > 0:
            self.active.extend([when] * delta)
        for _ in range(-delta):
            self.active.popleft()
        if kind == "自動恢復":
            self.last = when
        if not self.active:
            self.last = None

    def change(self, when, kind, delta, reason, actor="系統", booking=None):
        previous_until = self.until
        prior = len(self.active)
        if prior + delta < 0:
            raise ValueError("減點不能超過目前有效點數。")
        self.apply(when, kind, delta)
        if delta > 0 and len(self.active) >= 3:
            self.until = max(self.until or when, when + WEEK)
        elif kind == "館員調整" and delta < 0 and len(self.active) < 3:
            self.until = None
        self.seq += 1
        self.db.execute("""INSERT INTO point_events VALUES
            (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (self.user, self.seq, when.isoformat(), kind, actor, reason, prior, delta,
             len(self.active), self.until.isoformat() if self.until else None, booking,
             "linked" if booking is not None else "pending"))
        if delta > 0:
            self.db.executemany("INSERT INTO point_units VALUES (?, ?, ?, ?)", [
                (self.user, self.seq, i, when.isoformat()) for i in range(delta)])

        event = f"points:{self.seq}"
        message = f"{kind} · {prior} → {len(self.active)} 點"
        if booking is not None:
            message += f" · 預約 #{booking}"
        if self.until != previous_until:
            if self.until:
                action = "延長" if previous_until else "啟動"
                message += f" · {action}停權至 {self.until:%Y/%m/%d %H:%M:%S}"
            else:
                message += " · 已解除停權"
        notify(self.db, event, kind, self.user, message)
        self.db.execute("UPDATE point_events SET notice_status='linked' WHERE username=? AND seq=?",
                        (self.user, self.seq))
        if booking is not None:
            self.db.execute("UPDATE no_show_points SET notice_status='linked' WHERE booking_id=?", (booking,))

    def advance(self, now):
        while True:
            due = max(self.active[0], self.last or self.active[0]) + WEEK if self.active else None
            if self.until and self.until <= now and (not due or self.until <= due):
                expired = self.until
                self.until = None
                self.change(expired, "停權到期", 0, "停權期滿")
            elif due and due <= now:
                self.change(due, "自動恢復", -1, "抵銷最早有效點數")
            else:
                break


def refresh(db, user, now):
    ledger = Ledger(db, user)
    # Import earlier F06 no-shows once, preserving their actual processing times.
    for key, stamp in rows(db, """SELECT booking_id, recorded_at FROM no_show_points n
            WHERE username=? AND NOT EXISTS (
              SELECT 1 FROM point_events e WHERE e.booking_id=n.booking_id)
            ORDER BY recorded_at, booking_id""", (user,)):
        when = datetime.fromisoformat(stamp)
        ledger.advance(when)
        ledger.change(when, "未到場", 1, f"預約 #{key} 未到場", booking=key)
    ledger.advance(now)
    return ledger


def account(path, user, clock, delta=None, reason="", actor=None):
    with closing(connect(path, named=True)) as db, db:
        lock_write(db)
        if not db.execute("SELECT 1 FROM users WHERE username=? AND role='student'", (user,)).fetchone():
            raise ValueError("找不到此學生帳號。")
        now = clock()
        ledger = refresh(db, user, now)
        if delta is not None:
            if not actor or not reason.strip():
                raise ValueError("請填寫調整原因。")
            if not re.fullmatch(r"[+-]?[0-9]+", str(delta)) or not int(delta):
                raise ValueError("請填寫非零整數。")
            if int(delta) > 1000:
                raise ValueError("單次加點上限為 1000 點。")
            ledger.change(now, "館員調整", int(delta), reason.strip(), actor)
        history = db.execute("""SELECT * FROM point_events WHERE username=?
            ORDER BY seq DESC""", (user,)).fetchall()
        return dict(score=len(ledger.active), until=ledger.until, history=history)
