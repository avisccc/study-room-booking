"""所有流程共用的列鎖。SQLite 會忽略 FOR UPDATE，不須判斷資料庫種類。

取得順序固定為：房間、學生、預約、候補、設備，同一類依 ID 排序。通知在核心交易提交後另行鎖定。
等待鎖的期間其他交易可能已提交，因此一律以 populate_existing 更新 Session 中的舊資料。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from app.models import Student, StudyRoom


def lock_rooms(session: Session, room_ids: Collection[str]) -> Sequence[StudyRoom]:
    return session.scalars(
        select(StudyRoom)
        .where(StudyRoom.id.in_(room_ids))
        .order_by(StudyRoom.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


def lock_students(session: Session, condition: ColumnElement[bool]) -> Sequence[Student]:
    # NO KEY UPDATE 彼此仍互斥，但不阻擋其他交易以外鍵引用該學生（寫入邀請、通知）。
    # 若用 FOR UPDATE，兩人同時互相邀請時會各自等待對方的學生列而死結。
    return session.scalars(
        select(Student)
        .where(condition)
        .order_by(Student.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).all()
