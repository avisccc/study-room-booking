from contextlib import closing
from datetime import datetime, timedelta

from flask import (
    Blueprint, request, session,
    redirect, url_for, render_template,
    flash, abort
)

from db_backend import connect, lock_write
from weekly_schedule import (
    init_schedule, local_now, managed_rooms
)
from student_identity import init_student_identities
from invitations import (
    create_invitation,
    respond_invitation,
    cancel_invitation,
    close_request,
)
from group_booking import (
    join_waitlist,
    withdraw_waitlist,
    expire_waitlist,
)


def create_group_blueprint(get_db_path):

    bp = Blueprint("group", __name__)

    @bp.route("/group-bookings", methods=["GET", "POST"])
    def index():

        username = session.get("username")

        if not username:
            return redirect(url_for("home"))

        if session.get("role") != "student":
            abort(403)

        path = get_db_path()
        init_schedule(path)

        with closing(connect(path)) as db, db:
            lock_write(db)
            init_student_identities(db)

        if request.method == "POST":

            action = request.form.get("action")
            key = request.form.get("id", "")

            room = request.form.get("room", "")
            day = request.form.get("date", "")
            start = request.form.get("start_time", "")
            end = request.form.get("end_time", "")

            error = None
            message = ""

            if action == "invite":
                raw = request.form.get("members", "")

                identifiers = (
                    raw.replace("，", ",")
                    .replace("\n", ",")
                    .split(",")
                )

                identifiers = [
                    value.strip() for value in identifiers
                    if value.strip()
                ]

                _, error = create_invitation(
                    path, username, room,
                    day, start, end,
                    identifiers,
                    request.form.get("allow_waitlist") == "1"
                )
                message = "多人邀請已送出。"

            elif action == "join":
                _, error = join_waitlist(
                    path, username, room,
                    day, start, end
                )
                message = "已加入候補名單。"

            elif action in ("accept", "reject"):
                result, error = respond_invitation(
                    path, key, username,
                    action == "accept"
                )

                labels = {
                    "pending": "回覆成功，等待其他受邀者。",
                    "confirmed": "多人預約已成立。",
                    "waiting": "已轉為多人候補。",
                    "cancelled": "邀請已取消。"
                }

                message = labels.get(
                    result, "回覆完成。"
                )

            elif action == "cancel":
                error = cancel_invitation(
                    path, key, username
                )
                message = "邀請已取消。"

            elif action == "withdraw":
                error = withdraw_waitlist(
                    path, username, key
                )
                message = "已退出候補。"

            else:
                abort(400)

            flash(
                error or message,
                "error" if error else "success"
            )

            if (
                action in ("accept", "reject")
                and request.form.get("return_to") == "notifications"
            ):
                return redirect(url_for("notifications"))

            return redirect(url_for("group.index"))

        now = local_now()

        with closing(connect(path)) as db, db:
            lock_write(db)

            expire_waitlist(
                db, now, username=username
            )

            invites = db.execute("""
                SELECT id, username, room,
                       slot_date, start_time,
                       end_time, status
                FROM invitation_requests
                WHERE username = ?
                   OR id IN (
                       SELECT request_id
                       FROM invitation_members
                       WHERE username = ?
                   )
                ORDER BY created_at DESC
            """, (username, username)).fetchall()

            invitation_items = []

            for row in invites:

                key, owner, room, day, start, end, status = row

                if status == "pending" and now >= (
                    datetime.fromisoformat(f"{day}T{start}")
                ):
                    close_request(
                        db, key, owner, now,
                        "邀請已逾期。"
                    )
                    status = "cancelled"

                members = db.execute("""
                    SELECT username, status
                    FROM invitation_members
                    WHERE request_id = ?
                    ORDER BY username
                """, (key,)).fetchall()

                invitation_items.append({
                    "id": key,
                    "owner": owner,
                    "room": room,
                    "date": day,
                    "start": start,
                    "end": end,
                    "status": status,
                    "members": members,
                    "my_status": dict(members).get(username)
                })

            waitlist_items = db.execute("""
                SELECT id, username, room,
                       slot_date, start_time,
                       end_time, status, reason
                FROM waitlist_entries
                WHERE username = ?
                   OR id IN (
                       SELECT waitlist_id
                       FROM waitlist_members
                       WHERE username = ?
                   )
                ORDER BY joined_at DESC
            """, (username, username)).fetchall()

            participations = db.execute("""
                SELECT r.room, r.slot_date,
                       r.start_time, r.end_time,
                       r.username, r.cancelled_at,
                       o.outcome
                FROM reservations r
                JOIN reservation_members m
                    ON m.reservation_id = r.id
                LEFT JOIN reservation_outcomes o
                    ON o.booking_id = r.id
                WHERE m.username = ?
                ORDER BY r.slot_date DESC,
                         r.start_time DESC
            """, (username,)).fetchall()

        rooms = [
            room for room in managed_rooms(path)
            if room["active"]
        ]

        return render_template(
            "group_bookings.html",
            username=username,
            rooms=rooms,
            invitations=invitation_items,
            waitlists=waitlist_items,
            participations=participations,
            today=now.date().isoformat(),
            tomorrow=(
                now.date() + timedelta(days=1)
            ).isoformat()
        )

    return bp