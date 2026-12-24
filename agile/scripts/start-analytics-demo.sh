#!/bin/bash

set -e

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

if [ -f .venv/bin/activate ]; then
    source .venv/bin/activate
elif [ -f .venv/Scripts/activate ]; then
    source .venv/Scripts/activate
else
    echo "請先建立 Python 虛擬環境並安裝專案依賴。"
    exit 1
fi

unset DATABASE_URL TEST_DATABASE_URL VERCEL

mkdir -p ~/.study-room-analytics-demo

export DB_PATH="$HOME/.study-room-analytics-demo/analytics.db"
export ANALYTICS_DEMO=1
export STUDENT_PASSWORD="student123"
export ADMIN_PASSWORD="admin123"
export SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

if [ ! -f "$DB_PATH" ]; then

PYTHONPATH=agile/app python3 - <<'PY'
import os
import random
import sqlite3

from datetime import datetime, timedelta
from uuid import uuid4
from database import init_db
from weekly_schedule import init_schedule, local_today

random.seed(42)
path = os.environ["DB_PATH"]

init_db()
init_schedule(path)

today = local_today()

rooms = [
    ("示範討論室 A", 4, 0.85),
    ("示範討論室 B", 6, 0.72),
    ("示範討論室 C", 8, 0.55),
    ("示範討論室 D", 4, 0.35)
]

count = 0

with sqlite3.connect(path) as db:

    for room, capacity, popularity in rooms:

        db.execute("""
            INSERT INTO room_status VALUES (?, 1)
        """, (room,))

        db.execute("""
            INSERT INTO room_profiles VALUES (?, ?, ?)
        """, (room, capacity, "白板、投影機"))

    for offset in range(1, 1096):

        day = today - timedelta(days=offset)
        day_text = day.isoformat()

        weekend = day.weekday() >= 5

        for room, capacity, popularity in rooms:

            for hour in range(8, 22, 2):

                start = datetime.combine(
                    day, datetime.min.time()
                ) + timedelta(hours=hour)

                end = start + timedelta(hours=2)

                for slot_hour in range(hour, hour + 2):
                    db.execute("""
                        INSERT INTO schedule_slots
                        VALUES (?, ?, ?, ?, 0)
                    """, (
                        room, day_text,
                        f"{slot_hour:02}:00",
                        f"{slot_hour + 1:02}:00"
                    ))

                if 14 <= hour < 18:
                    demand = 0.95
                elif 10 <= hour < 14:
                    demand = 0.70
                elif 18 <= hour < 20:
                    demand = 0.45
                else:
                    demand = 0.18

                probability = popularity * demand

                if weekend:
                    probability *= 0.45

                if random.random() > probability:
                    continue

                user = f"demo-student-{random.randint(1, 50):02d}"

                booking = db.execute("""
                    INSERT INTO reservations
                        (room, slot_date, start_time,
                         end_time, username)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    room, day_text,
                    start.strftime("%H:%M"),
                    end.strftime("%H:%M"),
                    user
                ))

                booking_id = booking.lastrowid
                count += 1

                if random.random() < 0.04:

                    db.execute("""
                        INSERT INTO reservation_outcomes
                        VALUES (?, ?, ?, ?, ?)
                    """, (
                        booking_id,
                        "未到場",
                        (start + timedelta(minutes=11)).isoformat(),
                        "模擬未到場紀錄",
                        "demo"
                    ))

                    continue

                checked = start + timedelta(
                    minutes=random.randint(0, 8)
                )

                finished = end - timedelta(
                    minutes=random.randint(0, 20)
                )

                db.execute("""
                    INSERT INTO check_ins VALUES (?, ?, ?)
                """, (
                    booking_id,
                    checked.isoformat(),
                    "admin01"
                ))

                db.execute("""
                    INSERT INTO reservation_outcomes
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    booking_id,
                    "已完成",
                    finished.isoformat(),
                    "模擬使用完成",
                    "demo"
                ))

                for device in (
                    "light", "air_conditioner", "door", "power"
                ):

                    if device == "air_conditioner" and random.random() < 0.25:
                        continue

                    for action, stamp in [
                        ("ON", checked),
                        ("OFF", finished)
                    ]:
                        db.execute("""
                            INSERT INTO device_logs
                                (id, room, device, reservation_id,
                                 action, reason, occurred_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                        """, (
                            uuid4().hex,
                            room,
                            device,
                            booking_id,
                            action,
                            "展示用歷史設備紀錄",
                            stamp.isoformat()
                        ))

print("三年展示資料建立成功！")
print("累計預約筆數：", count)
print("展示資料庫：", path)
PY

fi

echo "正在啟動智慧數據分析展示網站"

python3 -m flask --app agile/app/app.py run --port 5003
