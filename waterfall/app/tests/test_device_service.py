from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import create_app
from app.extensions import db
from app.models import StudyRoom, VirtualDevice
from app.services.device_service import (
    deactivate_room_devices_on_end_or_no_show,
    list_virtual_devices,
    set_room_device_power,
)


@pytest.fixture()
def app_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "device-test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        room = StudyRoom(name="R101", capacity=4, equipment_tags=["whiteboard"], is_active=True)
        db.session.add(room)
        db.session.flush()
        dev = VirtualDevice(room_id=room.id, name="R101 門禁與電源", trigger_reason="INIT")
        db.session.add(dev)
        db.session.commit()
        yield room, dev


def test_device_toggle_and_no_duplicate_close(app_ctx) -> None:
    room, dev = app_ctx
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)

    changed_on = set_room_device_power(
        room.id, on=True, reason="REQUESTER_ACTIVATION", now=t0, session=db.session
    )
    db.session.commit()
    assert len(changed_on) == 1
    assert changed_on[0].is_activated is True

    # 重複關閉時僅第一次更新，第二次回傳空清單且保留原關閉時間與原因
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)
    closed_first = deactivate_room_devices_on_end_or_no_show(room.id, "COMPLETED", now=t1, session=db.session)
    db.session.commit()
    assert len(closed_first) == 1
    assert closed_first[0].trigger_reason == "COMPLETED"

    closed_second = deactivate_room_devices_on_end_or_no_show(room.id, "NO_SHOW", now=t2, session=db.session)
    db.session.commit()
    assert closed_second == []

    refreshed = list_virtual_devices(room_id=room.id, session=db.session)[0]
    assert refreshed.is_activated is False
    assert refreshed.trigger_reason == "COMPLETED"
    assert refreshed.updated_at.replace(tzinfo=timezone.utc) == t1