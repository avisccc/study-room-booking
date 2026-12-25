from notifications import inbox, retry, unread_count, staff_count
from penalties import account
from attendance import finish, refresh_visible
from devices import DEVICES, device_snapshot, set_devices
from db_backend import connect, target
from datetime import date, datetime, time, timedelta
from contextlib import closing
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash
from flask import Flask, render_template, request, session, redirect, url_for, flash, abort
import os
import json
from functools import wraps
from group_routes import create_group_blueprint

from weekly_schedule import (
    recent_room_changes, set_weekly, weekly_rules, check_in, save_room, book_slot, cancel_reservation, init_schedule, local_now, local_today,
    reservations_for_student, reschedule_options, reschedule_reservation,
    reservations_for_admin, managed_rooms, set_room_opening_hours, set_room_status, slots_for_time_range, weekly_slots,
)

app = Flask(__name__)
CSRFProtect(app)
app.secret_key = os.environ["SECRET_KEY"]

# 資料庫位置
DB_PATH = target()

def require_role(role=None):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if "username" not in session:
                return redirect(url_for("home"))

            if role is not None and session.get("role") != role:
                return "沒有權限進入管理員頁面", 403

            return view(*args, **kwargs)

        return wrapper

    return decorator


# 登入頁面
@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        # 連接資料庫
        with closing(connect(DB_PATH, named=True)) as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()

        # 驗證密碼
        if user and check_password_hash(
            user["password_hash"], password
        ):
            session.clear()
            session["username"] = user["username"]
            session["role"] = user["role"]

            return redirect(url_for("dashboard"))

        return render_template("login.html", login_failed=True, username=username)

    return render_template("login.html")


# 學生與管理員首頁
@app.route("/dashboard")
@require_role()
def dashboard():
    init_schedule(DB_PATH)
    if session["role"] == "admin":
        return render_template("admin.html")

    filters = {
        key: request.args.get(key, "")
        for key in ("date", "start_time", "end_time")
    }
    people = request.args.get("people", "").strip()
    equipment = request.args.get("equipment", "").strip()
    filters.update(people=people, equipment=equipment)
    if people and (not people.isascii() or not people.isdecimal() or
                   len(people) > 10 or not 1 <= int(people) <= 2147483647):
        return render_template("student.html", slots=[], filters=filters,
                               filter_error="請輸入正整數人數。"), 400
    tags = equipment.replace("，", "、").replace(",", "、").split("、")
    required = {tag.strip().casefold() for tag in tags if tag.strip()}

    def matching(slots):
        return [
            slot for slot in slots
            if (not people or (slot["capacity"] or 0) >= int(people))
            and required.issubset((slot["equipment"] or "").casefold().split("、"))
        ]

    def display(slots, **options):
        matches = matching(slots)
        if refresh_visible(DB_PATH, matches, local_now):
            slots = weekly_slots(DB_PATH) if options.get("show_week") else slots_for_time_range(
                DB_PATH, date.fromisoformat(filters["date"]).isoformat(),
                filters["start_time"] or "00:00", filters["end_time"] or "24:00")
            matches = matching(slots)
        return render_template("student.html", slots=matches, filters=filters, **options)

    if not any(filters.values()):
        filters["date"] = local_today().isoformat()
        show_week = request.args.get("view") == "week"
        slots = weekly_slots(DB_PATH) if show_week else slots_for_time_range(DB_PATH, filters["date"])
        return display(slots, show_week=show_week)

    try:
        slot_date = date.fromisoformat(filters["date"])
        if not filters["start_time"] and not filters["end_time"]:
            slots = slots_for_time_range(DB_PATH, slot_date.isoformat())
            return display(slots, filtered=True)
        start = time.fromisoformat(filters["start_time"])
        end = time.fromisoformat(filters["end_time"])
        if (
            filters["date"] != slot_date.isoformat()
            or filters["start_time"] != start.isoformat(timespec="minutes")
            or filters["end_time"] != end.isoformat(timespec="minutes")
            or start >= end
        ):
            raise ValueError
    except ValueError:
        return render_template(
            "student.html", slots=[], filters=filters,
            filter_error="請選擇日期和起訖時間，結束時間必須晚於開始時間。",
        ), 400

    slots = slots_for_time_range(
        DB_PATH, filters["date"], filters["start_time"], filters["end_time"]
    )
    return display(slots, filtered=True)


@app.context_processor
def schedule_clock():
    now = local_now()
    return {"schedule_now": now.isoformat(timespec="minutes"), "tomorrow": (now.date() + timedelta(days=1)).isoformat()}


@app.post("/reservations")
def create_reservation():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    room, slot_date, start_time, end_time = (
        request.form.get(key, "") for key in ("room", "date", "start_time", "end_time")
    )
    init_schedule(DB_PATH)
    error = book_slot(DB_PATH, session["username"], room, slot_date, start_time, end_time)
    if error:
        flash(error, "error")
    else:
        flash("預約成功。", "success")
    if request.form.get("filter_view") == "week":
        return redirect(url_for("dashboard", view="week", selected=slot_date))
    filters = {key: request.form["filter_" + key]
               for key in ("start_time", "end_time", "people", "equipment")
               if request.form.get("filter_" + key)}
    return redirect(url_for("dashboard", date=slot_date, **filters))


@app.get("/reservations/mine")
def my_reservations():
    username = session.get("username")
    if not username:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    init_schedule(DB_PATH)
    reservations = reservations_for_student(DB_PATH, username)
    now = local_now()
    cutoff = now + timedelta(hours=3)
    editable = {row["id"]: row for row in reservations
                if not row["cancelled_at"] and not row["outcome"] and not row["checked_at"]
                and datetime.fromisoformat(row["slot_date"] + "T" + row["start_time"]) >= cutoff}
    edit_id = request.args.get("edit", type=int)
    editing = editable.get(edit_id)
    choices = []
    selected_day = None
    if editing:
        raw_day = request.args.get("new_date", editing["slot_date"])
        try:
            selected_day = date.fromisoformat(raw_day)
            if selected_day < now.date() or selected_day.isoformat() != raw_day:
                raise ValueError
        except ValueError:
            flash("請選擇今天或之後的有效日期。", "error")
            selected_day = date.fromisoformat(editing["slot_date"])
        fields = ("room", "slot_date", "start_time", "end_time")
        choices = [slot for slot in reschedule_options(DB_PATH, edit_id, cutoff, selected_day)
                   if any(slot[key] != editing[key] for key in fields)]
    elif edit_id is not None:
        flash("這筆預約目前無法修改，請確認狀態與時間。", "error")
    view = request.args.get("view", "all")
    if editing or view not in ("current", "history"):
        view = "all"
    current = [r for r in reservations if not r["cancelled_at"] and not r["outcome"]]
    history = [r for r in reservations if r["cancelled_at"] or r["outcome"]]
    groups = {"all": reservations, "current": current, "history": history}
    return render_template("student.html", my_bookings=groups[view], editing=editing,
                           booking_view=view, groups=groups, selected_day=selected_day, today=now.date(),
                           choices=choices, editable=editable)


@app.post("/reservations/cancel")
def cancel_my_reservation():
    username = session.get("username")
    if not username:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    init_schedule(DB_PATH)
    found, error = cancel_reservation(
        DB_PATH, username, request.form.get("room", ""), request.form.get("date", ""),
        request.form.get("start_time", ""), request.form.get("reservation_id"),
    )
    if not found:
        abort(403)
    if error:
        flash(error, "error")
    else:
        flash("預約已取消。", "success")
    return redirect(url_for("my_reservations"))


@app.post("/reservations/reschedule")
def reschedule_my_reservation():
    username = session.get("username")
    if not username:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    reservation_id = request.form.get("reservation_id", type=int)
    if "target" in request.form:
        try:
            target = json.loads(request.form["target"])
        except ValueError:
            abort(400)
        if not isinstance(target, list) or len(target) != 4 or not all(isinstance(value, str) for value in target):
            abort(400)
    else:
        target = tuple(request.form.get(key, "") for key in ("room", "date", "start_time", "end_time"))

    init_schedule(DB_PATH)
    found, error = reschedule_reservation(DB_PATH, username, reservation_id, target)
    if not found:
        abort(403)
    if error:
        flash(error, "error")
    else:
        flash("預約已修改。", "success")
    return redirect(url_for("my_reservations"))



@app.get("/admin/analytics")
@require_role("admin")
def admin_analytics():
    import csv
    import io
    from flask import Response
    from analytics import build_report, history_start

    init_schedule(DB_PATH)

    now = local_now()
    today = now.date()

    period = request.args.get("period", "30")
    start_day = today - timedelta(days=29)
    end_day = today

    try:
        if period == "all":
            start_day = history_start(DB_PATH, today)

        elif period == "custom":
            start_day = date.fromisoformat(
                request.args.get("start", "")
            )
            end_day = date.fromisoformat(
                request.args.get("end", "")
            )

        elif period in ("7", "30", "90", "365"):
            start_day = today - timedelta(
                days=int(period) - 1
            )

        else:
            raise ValueError("無效的統計期間。")

        report = build_report(
            DB_PATH, start_day, end_day, now
        )

    except ValueError as error:
        return render_template(
            "analytics.html",
            report=None,
            error=str(error),
            period=period,
            start=request.args.get("start", ""),
            end=request.args.get("end", ""),
            today=today.isoformat()
        ), 400

    if request.args.get("download") == "csv":
        output = io.StringIO()
        writer = csv.writer(output)

        def safe_cell(value):
            if isinstance(value, str) and value.lstrip().startswith(
                ("=", "+", "-", "@", "\t", "\r")
            ):
                return "'" + value
            return value

        def write(row):
            writer.writerow([safe_cell(value) for value in row])

        write(["統計區間", report["start_date"], report["end_date"]])
        write(["類別", "名稱", "數值", "單位"])

        for key, value in report["summary"].items():
            write(["摘要", key, value, ""])

        for room in report["rooms"]:
            write(["討論室", room["room"], room["usage_hours"], "小時"])
            write(["房間預約", room["room"], room["bookings"], "筆"])
            write(["房間設備", room["room"], room["device_hours"], "小時"])

        for device in report["devices"]:
            write(["設備", device["label"], device["hours"], "小時"])

        for item in report["trend"]:
            write(["使用趨勢", item["date"], item["hours"], "小時"])

        for hour, value in enumerate(report["hourly"]):
            write(["時段", f"{hour:02d}:00", value, "小時"])

        weekdays = ["一", "二", "三", "四", "五", "六", "日"]

        for day, values in enumerate(report["heatmap"]):
            for hour, value in enumerate(values):
                write([
                    "熱力圖",
                    f"週{weekdays[day]} {hour:02d}:00",
                    value,
                    "房間小時"
                ])

        for day, values in enumerate(report["average_heatmap"]):
            for hour, value in enumerate(values):
                samples = report["heatmap_counts"][day][hour]
                write([
                    "平均需求",
                    f"週{weekdays[day]} {hour:02d}:00",
                    value if samples else "",
                    "平均房間數"
                ])

        name = f"analytics-{start_day}-{end_day}.csv"

        return Response(
            "\ufeff" + output.getvalue(),
            content_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"'
            }
        )

    return render_template(
        "analytics.html",
        report=report,
        demo_mode=os.getenv("ANALYTICS_DEMO") == "1",
        error=None,
        period=period,
        start=start_day.isoformat(),
        end=end_day.isoformat(),
        today=today.isoformat()
    )


@app.route("/admin")
@require_role("admin")
def admin_page():
    init_schedule(DB_PATH)
    return render_template("admin.html")


@app.get("/admin/rooms")
def admin_rooms():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    page = min(100_000_000, max(1, request.args.get("log_page", 1, type=int)))
    changes = recent_room_changes(DB_PATH, page)
    return render_template("admin.html", rooms=managed_rooms(DB_PATH), rules=weekly_rules(DB_PATH),
                           room_changes=changes[:10], log_page=page, more_changes=len(changes) > 10)


@app.post("/admin/rooms/weekly")
def update_weekly():
    if not session.get("username"):
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    form = request.form
    remove = form.get("action") == "remove"
    error = set_weekly(DB_PATH, form.get("name"), form.getlist("weekday"),
                       form.get("start_time"), form.get("end_time"), remove, actor=session["username"])
    message = "已移除每週設定，單日時段仍保留。" if remove else "已儲存每週時段，單日設定優先。"
    flash(error or message, "error" if error else "success")
    return redirect(url_for("admin_rooms"))


@app.post("/admin/rooms/profile")
def update_room_profile():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    values = (request.form.get(k, "") for k in ("original", "name", "capacity", "equipment"))
    error = save_room(DB_PATH, *values)
    flash(error or "討論室資料已儲存。", "error" if error else "success")
    return redirect(url_for("admin_rooms"))


@app.post("/admin/rooms/status")
def update_room_status():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)

    active = request.form.get("active")
    if active not in ("0", "1"):
        abort(400)
    init_schedule(DB_PATH)
    error = set_room_status(DB_PATH, request.form.get("name", ""), active == "1", actor=session["username"])
    flash(error or "討論室狀態已更新。", "error" if error else "success")
    return redirect(url_for("admin_rooms"))


@app.post("/admin/rooms/opening-hours")
def update_room_opening_hours():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)

    init_schedule(DB_PATH)
    values = (request.form.get(key, "") for key in ("name", "date", "start_time", "end_time"))
    error = set_room_opening_hours(DB_PATH, *values, actor=session["username"])
    flash(error or "開放時段已更新。", "error" if error else "success")
    return redirect(url_for("admin_rooms"))


@app.post("/admin/reservations/<int:reservation_id>/finish")
def admin_finish(reservation_id):
    if not session.get("username"):
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    error = finish(DB_PATH, reservation_id, session["username"], local_now)
    flash(error or "已完成使用。", "error" if error else "success")
    filters = {key: request.args[key] for key in ("date", "room", "start_time", "end_time")
               if key in request.args}
    return redirect(url_for("admin_reservations", **filters))


@app.post("/admin/reservations/<int:reservation_id>/check-in")
def admin_check_in(reservation_id):
    if not session.get("username"):
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    error = check_in(DB_PATH, reservation_id, request.form.get("owner"), session["username"])
    flash(error or "報到成功。", "error" if error else "success")
    filters = {key: request.args[key] for key in ("date", "room", "start_time", "end_time")
               if key in request.args}
    return redirect(url_for("admin_reservations", **filters))


@app.get("/admin/reservations")
def admin_reservations():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)

    mode = request.args.get("mode", "all")
    filters = {
        "date": request.args.get("date", local_today().isoformat()),
        "room": request.args.get("room", ""),
        "start_time": request.args.get("start_time", ""),
        "end_time": request.args.get("end_time", ""),
    }
    init_schedule(DB_PATH)
    room_choices = managed_rooms(DB_PATH)
    error = None
    bookings = []
    try:
        day = date.fromisoformat(filters["date"]).isoformat()
        if filters["start_time"] or filters["end_time"]:
            start = time.fromisoformat(filters["start_time"])
            end = time.fromisoformat(filters["end_time"])
            if (
                start.isoformat(timespec="minutes") != filters["start_time"]
                or end.isoformat(timespec="minutes") != filters["end_time"]
                or start >= end
            ):
                raise ValueError
        bookings = reservations_for_admin(
            DB_PATH, day, filters["room"], filters["start_time"], filters["end_time"], mode,
        )
    except ValueError:
        error = "請選擇有效日期。設定時間時，請同時填寫起訖時間，且結束時間須晚於開始時間。"
    return render_template(
        "admin.html", mode=mode, bookings=bookings, filters=filters, room_choices=room_choices, query_error=error,
    ), 400 if error else 200


@app.template_global()
def mail_count():
    counter = staff_count if session["role"] == "admin" else unread_count
    return counter(DB_PATH, session["username"])


@app.get("/admin/notifications/unread")
@app.post("/admin/notifications/read")
def staff_badge():
    return badge_response("admin", staff_count)


@app.get("/notifications/unread")
@app.post("/notifications/read")
def student_badge():
    return badge_response("student", unread_count)


def badge_response(role, counter):
    if not session.get("username") or session.get("role") != role:
        abort(403)
    ids = request.get_json() if request.method == "POST" else []
    if not isinstance(ids, list) or len(ids) > 100 or any(
        not isinstance(key, str) or len(key) != 32 or not key.isalnum() for key in ids
    ):
        abort(400)
    return {"count": counter(DB_PATH, session["username"], ids)}, 200, {"Cache-Control": "no-store"}


@app.get("/notifications")
def notifications():
    if not session.get("username"):
        return redirect(url_for("home"))
    if session.get("role") not in ("admin", "student"):
        abort(403)
    init_schedule(DB_PATH)
    admin = session["role"] == "admin"
    return render_template("notifications.html", admin=admin,
                           items=inbox(DB_PATH, None, session["username"]) if admin else inbox(DB_PATH, session["username"], with_invites=True))


@app.post("/notifications/<key>/retry")
def retry_notification(key):
    if not session.get("username") or session.get("role") != "admin":
        abort(403)
    flash(retry(DB_PATH, key, session["username"]))
    return redirect(url_for("notifications"))


@app.get("/points")
def my_points():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)
    init_schedule(DB_PATH)
    user = session["username"]
    return render_template("points.html", admin=False, user=user,
                           info=account(DB_PATH, user, local_now))


@app.route("/admin/points", methods=["GET", "POST"])
def admin_points():
    if "username" not in session:
        return redirect(url_for("home"))
    if session.get("role") != "admin":
        abort(403)
    init_schedule(DB_PATH)
    post = request.method == "POST"
    user = (request.form if post else request.args).get("username", "").strip()
    info = None
    try:
        if post:
            account(DB_PATH, user, local_now, request.form.get("delta", ""),
                    request.form.get("reason", ""), session["username"])
            flash("點數已調整。")
            return redirect(url_for("admin_points", username=user))
        if user:
            info = account(DB_PATH, user, local_now)
    except ValueError as error:
        flash(str(error))
        return render_template("points.html", admin=True, user=user, info=None), 400
    return render_template("points.html", admin=True, user=user, info=info)

@app.post("/reservations/<int:reservation_id>/devices")
def enable_devices(reservation_id):
    if not session.get("username"):
        return redirect(url_for("home"))

    if session.get("role") != "student":
        abort(403)

    device = request.form.get("device", "all")
    action = request.form.get("action", "on")
    if (device != "all" and device not in DEVICES) or action not in ("on", "off"):
        abort(400)

    init_schedule(DB_PATH)
    error = set_devices(
        DB_PATH,
        reservation_id,
        session["username"],
        local_now(),
        device=None if device == "all" else device,
        active=(action == "on")
    )

    if error:
        flash(error, "error")
    else:
        labels = {
            "light": "照明", "air_conditioner": "空調",
            "door": "門禁", "power": "電源", "all": "全部設備"
        }
        flash(f"{labels[device]}已{'啟用' if action == 'on' else '關閉'}。", "success")

    return redirect(url_for("control_devices", reservation_id=reservation_id))


@app.get("/reservations/<int:reservation_id>/devices")
def control_devices(reservation_id):
    if not session.get("username"):
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    init_schedule(DB_PATH)
    snapshot = device_snapshot(
        DB_PATH, reservation_id, session["username"], local_now()
    )
    if snapshot is None:
        abort(403)

    # 前端依預約狀態顯示按鈕；每次 POST 仍由 set_devices 重新驗證權限。
    bookings = reservations_for_student(DB_PATH, session["username"])
    booking = next((row for row in bookings if row["id"] == reservation_id), None)
    if booking is None:
        abort(403)

    now = local_now()
    can_control = bool(
        booking["checked_at"] and not booking["cancelled_at"]
        and not booking["outcome"]
        and datetime.fromisoformat(booking["slot_date"] + "T" + booking["start_time"])
        <= now <
        datetime.fromisoformat(booking["slot_date"] + "T" + booking["end_time"])
    )

    return render_template(
        "devices.html", snapshot=snapshot, reservation_id=reservation_id,
        is_control=True, can_control=can_control
    )


@app.get("/devices/<int:reservation_id>")
def virtual_devices(reservation_id):
    if not session.get("username"):
        return redirect(url_for("home"))

    if session.get("role") != "student":
        abort(403)

    init_schedule(DB_PATH)

    snapshot = device_snapshot(
        DB_PATH,
        reservation_id,
        session["username"],
        local_now()
    )

    if snapshot is None:
        abort(403)

    return render_template(
        "devices.html", snapshot=snapshot, reservation_id=reservation_id,
        is_control=False, can_control=False
    )

# 登出功能
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))

app.register_blueprint(
    create_group_blueprint(lambda: DB_PATH)
)

# 啟動 Flask
if __name__ == "__main__":
    app.run(debug=False)
