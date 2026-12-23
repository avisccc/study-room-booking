from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    LibrarianAccount,
    PenaltyPointItem,
    RoomOpenSchedule,
    Student,
    StudyRoom,
    SuspensionRecord,
    VirtualDevice,
)


def main() -> None:
    load_dotenv()
    student_pw = os.environ.get("SEED_STUDENT_PASSWORD")
    librarian_pw = os.environ.get("SEED_LIBRARIAN_PASSWORD")
    if not student_pw or not librarian_pw:
        raise RuntimeError(
            "請先在本地 .env 設定 SEED_STUDENT_PASSWORD 與 SEED_LIBRARIAN_PASSWORD（勿提交 .env）。"
        )

    app = create_app()
    now = datetime.now(timezone.utc)

    with app.app_context():
        # 1. 共用館員帳號
        if not db.session.query(LibrarianAccount).filter_by(username="librarian").first():
            db.session.add(
                LibrarianAccount(
                    username="librarian",
                    password_hash=generate_password_hash(librarian_pw),
                )
            )

        # 2. 討論室、開放時間（週一至週日 08:00–22:00）與虛擬設備
        rooms_data = [
            ("R101", 4, ["whiteboard", "monitor"]),
            ("R102", 6, ["whiteboard", "projector"]),
            ("R201", 8, ["whiteboard", "monitor", "power_strip"]),
            ("R202", 4, ["whiteboard"]),
        ]
        for name, capacity, tags in rooms_data:
            room = db.session.query(StudyRoom).filter_by(name=name).first()
            if not room:
                room = StudyRoom(name=name, capacity=capacity, equipment_tags=tags, is_active=True)
                db.session.add(room)
                db.session.flush()
                for dow in range(7):
                    db.session.add(
                        RoomOpenSchedule(room_id=room.id, day_of_week=dow, open_hour=8, close_hour=22)
                    )
                db.session.add(
                    VirtualDevice(room_id=room.id, name=f"{name} 門禁與電源", trigger_reason="SEED_INIT")
                )

        # 3. 測試學生（涵蓋 0 點、1 點、3 點停權中、可測試跨 7 天自動恢復）
        students_data = [
            ("B11300001", "b11300001@example.edu.tw", "測試學生一", 0),
            ("B11300002", "b11300002@example.edu.tw", "測試學生二", 0),
            ("B11300003", "b11300003@example.edu.tw", "一點測試生", 1),
            ("B11300004", "b11300004@example.edu.tw", "停權測試生", 3),
            ("B11300005", "b11300005@example.edu.tw", "恢復測試生", 2),
        ]
        for sid, email, name, pts in students_data:
            stu = db.session.query(Student).filter_by(student_id=sid).first()
            if not stu:
                stu = Student(
                    student_id=sid,
                    email=email,
                    name=name,
                    password_hash=generate_password_hash(student_pw),
                    current_points=pts,
                )
                db.session.add(stu)
                db.session.flush()

                if sid == "B11300003":
                    db.session.add(PenaltyPointItem(student_id=stu.id, occurred_at=now - timedelta(days=2)))
                elif sid == "B11300004":
                    for days_ago in (5, 3, 1):
                        db.session.add(
                            PenaltyPointItem(student_id=stu.id, occurred_at=now - timedelta(days=days_ago))
                        )
                    db.session.add(
                        SuspensionRecord(
                            student_id=stu.id,
                            start_at=now - timedelta(days=1),
                            end_at=now + timedelta(days=6),
                            reason="種子資料：累計 3 點停權測試",
                            is_active=True,
                        )
                    )
                elif sid == "B11300005":
                    # 兩點皆超過 14 天，供日後驗證 FR-40 跨週期累積補算
                    for days_ago in (16, 15):
                        db.session.add(
                            PenaltyPointItem(student_id=stu.id, occurred_at=now - timedelta(days=days_ago))
                        )

        db.session.commit()
        print("Seed completed.")


if __name__ == "__main__":
    main()