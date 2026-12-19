
from contextlib import closing
from datetime import datetime
from uuid import uuid4

from db_backend import connect, lock_write

DEVICES = ("light", "air_conditioner", "door", "power")


def init_devices(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS device_states (
            room TEXT NOT NULL,
            device TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 0
                CHECK (active IN (0, 1)),
            reservation_id INTEGER REFERENCES reservations(id),
            updated_at TEXT NOT NULL,
            PRIMARY KEY (room, device)
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS device_logs (
            id TEXT PRIMARY KEY,
            room TEXT NOT NULL,
            device TEXT NOT NULL,
            reservation_id INTEGER REFERENCES reservations(id),
            action TEXT NOT NULL,
            reason TEXT NOT NULL,
            occurred_at TEXT NOT NULL
        )
    """)


def set_devices(db_path, reservation_id, username, now,
                device=None, active=True):

    from attendance import settle

    # 檢查設備名稱與操作指令
    if device is not None and device not in DEVICES:
        return "找不到指定的設備。"

    if not isinstance(active, bool):
        return "無效的設備操作。"

    # 決定要操作單一設備或全部設備
    targets = DEVICES if device is None else (device,)

    with closing(connect(db_path)) as db, db:
        lock_write(db)

        booking = db.execute("""
            SELECT room, username, slot_date,
                   start_time, end_time, cancelled_at
            FROM reservations
            WHERE id = ?
        """, (reservation_id,)).fetchone()

        if not booking:
            return "找不到預約。"

        room, owner, day, start, end, cancelled = booking

        if owner != username:
            return "你不是這筆預約的預約者。"

        if cancelled:
            return "預約已取消。"

        # 處理相關房間已到期的預約
        settle(db, now, "room=?", (room,))

        checked = db.execute("""
            SELECT checked_at FROM check_ins
            WHERE reservation_id = ?
        """, (reservation_id,)).fetchone()

        if not checked:
            return "尚未報到，無法操作設備。"

        outcome = db.execute("""
            SELECT outcome FROM reservation_outcomes
            WHERE booking_id = ?
        """, (reservation_id,)).fetchone()

        if outcome:
            return "預約已結束。"

        start_at = datetime.fromisoformat(f"{day}T{start}")
        end_at = datetime.fromisoformat(f"{day}T{end}")

        if not start_at <= now < end_at:
            return "目前不在有效使用時間內。"

        stamp = now.isoformat()
        action = "ON" if active else "OFF"
        reason = "預約者啟用設備" if active else "預約者關閉設備"

        # 取得房間目前的設備狀態
        rows = db.execute("""
            SELECT device, active, reservation_id
            FROM device_states
            WHERE room = ?
        """, (room,)).fetchall()

        states = {
            name: (status, booking_id)
            for name, status, booking_id in rows
        }

        # 避免操作其他預約正在使用的設備
        for name in targets:
            current = states.get(name)

            if current and current[0] == 1:
                if current[1] != reservation_id:
                    return "設備目前由其他預約使用。"

        # 更新指定設備
        for name in targets:
            current = states.get(name)
            current_active = bool(current[0]) if current else False

            # 狀態沒有改變，就不重複寫入紀錄
            if current_active == active:
                continue

            db.execute("""
                INSERT INTO device_states
                    (room, device, active,
                     reservation_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(room, device) DO UPDATE SET
                    active = excluded.active,
                    reservation_id = excluded.reservation_id,
                    updated_at = excluded.updated_at
            """, (
                room, name, int(active),
                reservation_id, stamp
            ))

            db.execute("""
                INSERT INTO device_logs
                    (id, room, device, reservation_id,
                     action, reason, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                str(uuid4()), room, name,
                reservation_id, action, reason, stamp
            ))

    return None


def activate_devices(db_path, reservation_id, username, now):
    return set_devices(
        db_path,
        reservation_id,
        username,
        now,
        device=None,
        active=True
    )


def deactivate_devices(db, reservation_id, now, reason):
    stamp = now.isoformat()

    rows = db.execute("""
        SELECT room, device
        FROM device_states
        WHERE reservation_id = ?
          AND active = 1
    """, (reservation_id,)).fetchall()

    for row in rows:
        if isinstance(row, dict):
            room = row["room"]
            device = row["device"]
        else:
            room, device = row
        db.execute("""
            UPDATE device_states
            SET active = 0, updated_at = ?
            WHERE room = ?
              AND device = ?
              AND reservation_id = ?
        """, (stamp, room, device, reservation_id))

        db.execute("""
            INSERT INTO device_logs
                (id, room, device, reservation_id,
                 action, reason, occurred_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            str(uuid4()), room, device,
            reservation_id, "OFF", reason, stamp
        ))


def device_snapshot(db_path, reservation_id, username, now):
    from attendance import settle

    with closing(connect(db_path, named=True)) as db, db:
        lock_write(db)

        booking = db.execute("""
            SELECT id, room, username
            FROM reservations
            WHERE id = ? AND username = ?
        """, (reservation_id, username)).fetchone()

        if not booking:
            return None

        settle(db, now, "id=?", (reservation_id,))

        rows = db.execute("""
            SELECT device, active
            FROM device_states
            WHERE reservation_id = ?
        """, (reservation_id,)).fetchall()

        states = {
            row["device"]: bool(row["active"])
            for row in rows
        }

        logs = db.execute("""
            SELECT device, action, reason, occurred_at
            FROM device_logs
            WHERE reservation_id = ?
            ORDER BY occurred_at DESC, device
        """, (reservation_id,)).fetchall()

        return {
            "room": booking["room"],
            "devices": [
                {
                    "name": device,
                    "active": states.get(device, False)
                }
                for device in DEVICES
            ],
            "logs": [dict(row) for row in logs]
        }
