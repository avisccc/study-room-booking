
import sqlite3
from datetime import date, time, timedelta
from functools import wraps
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash
from flask import Flask, render_template, request, session, redirect, url_for, flash, abort
import os
import json

from weekly_schedule import (
    book_slot, cancel_reservation, init_schedule, local_now, local_today,
    reservations_for_student, reschedule_reservation, slots_for_time_range, weekly_slots,
)

from config import get_db_path

app = Flask(__name__)
CSRFProtect(app)
app.secret_key = os.environ["SECRET_KEY"]

# 資料庫位置（統一由 config.py 決定）
DB_PATH = get_db_path()


def require_role(role=None):
    """登入與角色檢查集中在這裡（AI 審查建議 #10），取代各路由重複的 if 判斷。"""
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
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row

        # 查詢帳號
        user = conn.execute(
            "SELECT * FROM users WHERE username = ?",
            (username,)
        ).fetchone()

        conn.close()

        # 驗證密碼
        if user and check_password_hash(
            user["password_hash"], password
        ):
            session.clear()
            session["username"] = user["username"]
            session["role"] = user["role"]

            return redirect(url_for("dashboard"))

        return "帳號或密碼錯誤！"

    return render_template("login.html")


# 學生與管理員首頁
@app.route("/dashboard")
@require_role()
def dashboard():
    if session["role"] == "admin":
        return render_template("admin.html")

    init_schedule(DB_PATH)
    filters = {
        key: request.args.get(key, "")
        for key in ("date", "start_time", "end_time")
    }
    if not any(filters.values()):
        filters["date"] = local_today().isoformat()
        show_week = request.args.get("view") == "week"
        slots = weekly_slots(DB_PATH) if show_week else slots_for_time_range(DB_PATH, filters["date"])
        return render_template("student.html", slots=slots, filters=filters, show_week=show_week)

    try:
        slot_date = date.fromisoformat(filters["date"])
        if not filters["start_time"] and not filters["end_time"]:
            slots = slots_for_time_range(DB_PATH, slot_date.isoformat())
            return render_template("student.html", slots=slots, filters=filters, filtered=True)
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
    return render_template("student.html", slots=slots, filters=filters, filtered=True)


@app.context_processor
def schedule_clock():
    return {"schedule_now": local_now().isoformat(timespec="minutes")}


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
    return redirect(url_for("dashboard", date=slot_date) if slot_date else url_for("dashboard"))


@app.get("/reservations/mine")
def my_reservations():
    username = session.get("username")
    if not username:
        return redirect(url_for("home"))
    if session.get("role") != "student":
        abort(403)

    init_schedule(DB_PATH)
    reservations = reservations_for_student(DB_PATH, username)
    edit_id = request.args.get("edit", type=int)
    editing = next((row for row in reservations if row["id"] == edit_id and not row["cancelled_at"]), None)
    choices = []
    if editing:
        earliest = (local_now() + timedelta(hours=3)).isoformat(timespec="seconds")
        choices = [
            slot for slot in weekly_slots(DB_PATH)
            if not slot["reserved"] and f'{slot["slot_date"]}T{slot["start_time"]}:00' >= earliest
        ]
    return render_template("student.html", my_bookings=reservations, editing=editing, choices=choices)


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


@app.route("/admin")
@require_role("admin")
def admin_page():
    return render_template("admin.html")


# 登出功能
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


# 啟動 Flask
if __name__ == "__main__":
    app.run(debug=False)
