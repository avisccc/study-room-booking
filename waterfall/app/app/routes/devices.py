from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, render_template, request

from app.extensions import db
from app.services.device_service import list_virtual_devices

devices_bp = Blueprint("devices", __name__)


@devices_bp.get("/devices")
def list_devices_page() -> Any:
    room_id = request.args.get("room_id", "").strip() or None
    devices = list_virtual_devices(room_id=room_id, session=db.session)
    return render_template("devices/index.html", devices=devices)


@devices_bp.get("/api/devices")
def api_list_devices() -> Any:
    room_id = request.args.get("room_id", "").strip() or None
    devices = list_virtual_devices(room_id=room_id, session=db.session)
    return (
        jsonify(
            {
                "devices": [
                    {
                        "id": d.id,
                        "room_id": d.room_id,
                        "room_name": d.room.name if d.room else None,
                        "name": d.name,
                        "is_activated": d.is_activated,
                        "last_control_action": d.last_control_action,
                        "trigger_reason": d.trigger_reason,
                        "updated_at": d.updated_at.isoformat(),
                    }
                    for d in devices
                ]
            }
        ),
        200,
    )