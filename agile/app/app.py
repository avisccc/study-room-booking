
import sqlite3
from functools import wraps
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash
from flask import Flask, render_template, request, session, redirect, url_for
import os

from config import get_db_path

app = Flask(__name__)
CSRFProtect(app)
app.secret_key = os.environ["SECRET_KEY"]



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
        conn = sqlite3.connect(get_db_path())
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

    return render_template("student.html")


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
