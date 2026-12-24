"""A05。真實 Flask、CSRF、SQLAlchemy、TimeSlot 與 AvailabilityPolicy，替代未交付的 C 服務。"""

import re
import sys
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace

import pytest
from flask import render_template_string
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    Booking, BookingStatus, RoomOpenSchedule, WaitlistEntry, WaitlistStatus,
)
from app.services import auth_service, booking_lifecycle_service as lifecycle


def search(web, **query):
    params = dict(date="2026-12-24", start="10", end="12")
    params.update(query)
    return web.client.get("/student/rooms", query_string=params)


def booking(key, period, room="r1", status=BookingStatus.BOOKED):
    return Booking(
        id=key, requester_id="b", room_id=room, start_time=period.start, end_time=period.end, status=status,
    )


@pytest.mark.parametrize("dependency", ["auth", "clock", "room"])
def test_unimplemented_service_does_not_expose_rooms_or_break_health(web, dependency, monkeypatch):
    if dependency == "clock":
        monkeypatch.setitem(sys.modules, "app.time_utils", None)
    else:
        service = web.auth if dependency == "auth" else web.rooms
        service.side_effect = NotImplementedError("not ready")
    response = web.client.get("/student/rooms")
    assert response.status_code == 503 and "R101" not in response.text
    assert web.client.get("/health").status_code == 200
    web.reconcile.assert_not_called()


@pytest.mark.parametrize("path", ["/student", "/student/", "/student/rooms"])
def test_entry_uses_one_clock_local_time_and_validates_cookie_each_visit(web, path):
    response = web.client.get(path)
    assert response.status_code == 200 and response.cache_control.no_store
    assert "林同學" in response.text and "台北時間 12/24 06:00" in response.text
    assert "2026/12/24" in response.text and "07:00 – 08:00" in response.text
    web.clock.now.assert_called_once_with()
    assert web.auth.call_args.args == ("valid",)
    web.client.set_cookie("student_test", "revoked")
    denied = web.client.get(path, query_string={"student_db_id": "a"})
    assert denied.status_code == 401 and "R101" not in denied.text
    assert web.auth.call_count == 2 and web.rooms.call_count == 1


@pytest.mark.parametrize("role", ["missing", "LIBRARIAN", "no_student_id"])
def test_protected_search_rejects_unauthorized_before_any_query(web, role):
    if role == "missing":
        web.client.delete_cookie("student_test")
    else:
        web.auth.side_effect = None
        web.auth.return_value = auth_service.SessionIdentity(
            "id", "LIBRARIAN" if role == "LIBRARIAN" else "STUDENT",
            student_db_id="a" if role == "LIBRARIAN" else None,
        )
    response = search(web, student_db_id="a", role="STUDENT")
    assert response.status_code == (401 if role == "missing" else 403)
    web.rooms.assert_not_called()
    web.reconcile.assert_not_called()
    web.clock.now.assert_not_called()


def test_search_is_get_only_and_csrf_stays_enabled(web, app):
    assert app.config["WTF_CSRF_ENABLED"]
    assert web.client.post("/student/rooms").status_code == 405
    web.reconcile.assert_not_called()


def test_student_nav_uses_registered_logout_with_csrf(app, web):
    if "auth.logout_submit" not in app.view_functions:
        app.add_url_rule("/logout", "auth.logout_submit", lambda: ("", 204), methods=["POST"])
    html = web.client.get("/student/records").text
    form = re.search(r'<form class="logout" action="(/logout)" method="post">(.*?)</form>', html, re.S)
    assert form is not None
    token = re.search(r'name="csrf_token" value="([^"]+)"', form[2])[1]
    assert web.client.post(form[1]).status_code == 400
    assert web.client.post(form[1], data={"csrf_token": token}).status_code in (204, 302)


def test_shared_csrf_field_requires_the_same_browser_session(app):
    # A05 沒有變更用 POST。只在測試應用掛載表單，以實際 Flask-WTF 驗證共用欄位。
    @app.get("/test-form")
    def form():
        return render_template_string("{% from 'student/base.html' import csrf_field %}{{ csrf_field() }}")

    @app.post("/test-form")
    def submit():
        return "", 204

    client = app.test_client()
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/test-form").text)[1]
    assert client.post("/test-form").status_code == 400
    assert client.post("/test-form", data={"csrf_token": token + "x"}).status_code == 400
    assert app.test_client().post("/test-form", data={"csrf_token": token}).status_code == 400
    assert client.post("/test-form", data={"csrf_token": token}).status_code == 204


def test_default_search_after_23_uses_next_taipei_day(web, slot):
    web.clock.now.return_value = slot(23, 24).start + timedelta(minutes=30)
    response = web.client.get("/student/")
    assert "2026/12/25" in response.text and "00:00 – 01:00" in response.text
    assert web.deps.schedule.call_args.args[1:] == (slot(24, 25).start, slot(24, 25).end)


def test_combined_filter_and_specific_date_override(app, web, slot):
    with app.app_context():
        db.session.add(RoomOpenSchedule(room_id="r2", specific_date=slot(10, 11).start.astimezone(slot(10, 11).campus_tz).date(),
                                        open_hour=9, close_hour=18))
        db.session.commit()
    response = search(web, equipment=["projector", "whiteboard"], min_capacity=6)
    assert response.status_code == 200
    assert "R102" in response.text and "09:00–18:00" in response.text and "08:00–22:00" not in response.text
    assert all(s not in response.text for s in ("R101", "R103", "停用房", "隱藏標籤"))
    assert "1 / 1 間空閒" in response.text
    filters, = web.rooms.call_args.args
    assert filters.min_capacity == 6 and filters.equipment_tags == ("projector", "whiteboard")
    assert web.deps.schedule.call_args.args == ("r2", slot(10, 12).start, slot(10, 12).end)
    web.deps.eligibility.assert_not_called()


def test_no_results_do_not_trigger_unbounded_reconcile(web):
    response = search(web, min_capacity=9)
    assert response.status_code == 200 and "沒有符合條件" in response.text
    web.reconcile.assert_not_called()
    web.deps.schedule.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"date": "2026-02-29"}, {"date": ""}, {"date": "9999-12-31", "start": 23, "end": 25},
    {"start": -1}, {"start": "10:30"}, {"end": 10}, {"end": 8}, {"end": 15}, {"end": 28},
    {"min_capacity": 0}, {"min_capacity": -3}, {"min_capacity": "3.5"}, {"equipment": "隱藏標籤"},
])
def test_invalid_filters_are_rejected_before_reconcile(web, invalid):
    response = search(web, **invalid)
    assert response.status_code == 400 and 'role="alert"' in response.text
    assert "R101" not in response.text
    web.rooms.assert_not_called()
    web.reconcile.assert_not_called()


@pytest.mark.parametrize("end", [24, 25, 27])
def test_midnight_and_next_day_hours(app, web, slot, end):
    with app.app_context():
        db.session.add(RoomOpenSchedule(room_id="r1", day_of_week=4, open_hour=0, close_hour=4))
        db.session.commit()
    response = search(web, start=23, end=end)
    assert response.status_code == 200
    assert web.deps.schedule.call_args_list[0].args == ("r1", slot(23, end).start, slot(23, end).end)
    assert ("00:00–04:00" in response.text) == (end > 24)
    assert f"23:00 – 隔日 {end - 24:02}:00" in response.text


def test_policy_finds_overlap_but_not_adjacent_pending_or_cancelled(app, web, slot):
    with app.app_context():
        db.session.add_all([
            booking("earlier", slot(9, 11)), booking("adjacent", slot(8, 10), "r2"),
            booking("pending", slot(10, 11), "r2", BookingStatus.PENDING_CONFIRMATION),
            booking("cancelled", slot(10, 11), "r2", BookingStatus.CANCELLED),
            booking("checked", slot(11, 12), "r3", BookingStatus.CHECKED_IN),
        ])
        db.session.commit()
    response = search(web)
    assert response.status_code == 200 and "1 / 3 間空閒" in response.text
    assert response.text.count("已占用") == 2
    assert all(s not in response.text for s in ("其他預約者", "b@example.test", "no-b", "earlier"))
    web.reconcile.assert_not_called()


def test_closed_and_past_are_explained_not_listed_as_free(web):
    web.deps.schedule.return_value = False, "關閉"
    response = search(web, start=6, end=7)
    assert "0 / 3 間空閒" in response.text
    assert "開始時間須晚於現在" in response.text and "時段未完整落在開放時間內" in response.text
    assert response.text.count("不可預約") == 3


@pytest.mark.parametrize("failure", [None, "query", "delivery"])
def test_reconcile_exact_overlap_before_check_and_dispatch_only_after_commit(app, web, slot, failure):
    with app.app_context():
        db.session.add_all([
            booking("target", slot(5, 9), "r2"), booking("other", slot(5, 9)),
            booking("endpoint", slot(5, 7), "r2"), booking("later", slot(12, 13), "r2"),
        ])
        db.session.commit()
    commits = []

    def reconcile(scope, *, now, session):
        assert scope.room_ids == ("r2",) and scope.booking_ids == ("target",)
        assert scope.student_db_id is None
        assert now == web.clock.now.return_value and session is web.auth.call_args.kwargs["session"]
        event.listen(session, "after_commit", lambda s: commits.append(True))
        session.get(Booking, "target").status = BookingStatus.NO_SHOW
        return SimpleNamespace(enqueued_notification_ids=["n1", "n1", "n2"])

    def dispatch(ids, *, session):
        assert commits == [True] and ids == ("n1", "n2")
        assert session is web.auth.call_args.kwargs["session"]
        if failure == "delivery":
            raise RuntimeError("mail failure")
        return []

    web.reconcile.side_effect = reconcile
    web.dispatch.side_effect = dispatch
    if failure == "query":
        web.deps.schedule.side_effect = OperationalError("", {}, Exception("private"))
    response = search(web, start=7, end=9, equipment="projector")
    web.reconcile.assert_called_once()
    if failure == "query":
        assert response.status_code == 503 and "private" not in response.text
        assert commits == []
        web.dispatch.assert_not_called()
    else:
        assert response.status_code == 200 and "1 / 1 間空閒" in response.text
        web.dispatch.assert_called_once()
        assert commits == ([True] if failure else [True, True])
    with app.app_context():
        expected = BookingStatus.BOOKED if failure == "query" else BookingStatus.NO_SHOW
        assert db.session.get(Booking, "target").status == expected
        assert all(db.session.get(Booking, key).status == BookingStatus.BOOKED
                   for key in ("other", "endpoint", "later"))


def test_waitlist_scope_never_broadens_to_unrelated_records(app, web, slot, monkeypatch):
    with app.app_context():
        period = slot(5, 9)
        for room in ("r1", "r2"):
            db.session.add(WaitlistEntry(
                id=room, room_id=room, requester_id="b", start_time=period.start, end_time=period.end,
                status=WaitlistStatus.WAITING,
            ))
        db.session.commit()
    if not hasattr(lifecycle.ReconcileScope, "waitlist_ids"):
        assert search(web, start=7, end=9, equipment="projector").status_code == 503
        web.reconcile.assert_not_called()

        @dataclass(frozen=True)
        class Scope(lifecycle.ReconcileScope):
            waitlist_ids: tuple[str, ...] | None = None

        monkeypatch.setattr(lifecycle, "ReconcileScope", Scope)
    assert search(web, start=7, end=9, equipment="projector").status_code == 200
    scope = web.reconcile.call_args.args[0]
    assert scope.waitlist_ids == ("r2",) and scope.booking_ids == ()
    web.dispatch.assert_not_called()
