你是一位資深軟體架構師，請審查我們「討論室預約系統」的軟體設計。

## 審查範圍
請從以下四個角度找出設計問題：
1. 耦合（coupling）
2. 內聚（cohesion）
3. 資訊隱藏（information hiding）
4. SOLID（SRP、OCP、LSP、ISP、DIP）

## 輸出格式
請列出 **10 個** 問題，依嚴重程度排序，編號 1、2、3……。每個問題都必須包含以下 5 項：

- **Element**：有問題的類別、方法或模組名稱
- **Principle**：違反哪個原則
- **Why it matters**：為什麼重要（會造成什麼後果）
- **Concrete change**：具體要怎麼改（類別、介面、方法名稱）
- **Unit test**：一個能在修改後防止回歸（regression）的單元測試：寫出測試名稱、測試步驟與預期結果

最後用一個表格總結：編號｜Element｜Principle｜一句話建議。

## 系統背景
- 使用者：學生（輸入學號選擇身分，不用密碼）、館員（共用單一身分）
- 功能：查詢與預約討論室、多人邀請、候補與自動遞補、報到、未到場記點與停權、館員管理、模擬寄信通知、虛擬設備
- 技術：TypeScript、Next.js、Prisma、PostgreSQL；不使用背景排程，逾期狀態在操作時被動處理
- 另有一個 Python Flask 原型程式（附在最後），目前只做了登入

## 模組清單
| 模組 | 負責 | 主要類別 |
|---|---|---|
| RoomService | 房間、開放時間、可用時段查詢 | StudyRoom、RoomOpenSchedule |
| BookingService | 建立、修改、取消、報到、未到場、結束 | Booking、BookingStatus |
| InvitationService | 多人邀請、接受、拒絕 | BookingInvitation |
| WaitlistService | 候補申請、退出、自動遞補 | WaitlistEntry |
| PenaltyService | 記點、每 7 天恢復、停權 | PenaltyPointItem、PointAdjustmentLog、SuspensionRecord |
| LibrarianService | 館員操作與稽核紀錄 | LibrarianAuditLog |
| NotificationSender | 通知去重、模擬寄送、重試 | NotificationRecord |
| DeviceController | 虛擬設備開關 | VirtualDevice |

## 架構圖（Mermaid）
```mermaid
flowchart TB
    subgraph Client["使用者端（瀏覽器）"]
        SUI["學生頁面<br/>查詢房間・預約・邀請・候補・我的紀錄"]
        LUI["館員頁面<br/>房間/開放時間管理・報到・點數・通知重試"]
    end

    subgraph Next["Next.js 應用程式（部署於 Vercel）"]
        direction TB
        API["API 層<br/>Route Handlers /api/*<br/>身分檢查・輸入驗證・回傳錯誤原因"]
        subgraph Svc["服務層（業務規則）"]
            BS["BookingService<br/>預約・修改・取消・報到・未到場"]
            IS["InvitationService<br/>多人邀請"]
            WS["WaitlistService<br/>候補・自動遞補"]
            RS["RoomService<br/>房間・開放時間・查詢"]
            PS["PenaltyService<br/>記點・自動恢復・停權"]
            LS["LibrarianService<br/>館員操作＋稽核紀錄"]
        end
        subgraph Port["對外介面（Adapter）"]
            NS["NotificationSender<br/>MockMailAdapter"]
            DC["DeviceController<br/>VirtualDeviceAdapter"]
        end
        Repo["資料存取層<br/>Prisma Client"]
    end

    DB[("PostgreSQL<br/>Neon 免費方案")]

    SUI --> API
    LUI --> API
    API --> BS & IS & WS & RS & PS & LS
    BS --> WS
    BS --> PS
    BS --> NS
    BS --> DC
    IS --> NS
    WS --> NS
    BS & IS & WS & RS & PS & LS --> Repo
    NS --> Repo
    DC --> Repo
    Repo --> DB
```

## 類別圖（Mermaid）
```mermaid
classDiagram
    direction TB

    class Student {
        +String id
        +String studentId "已建檔學號"
        +String email "受邀查詢用"
        +String name
        +Int currentPoints "目前有效點數"
        +DateTime lastAutoDecayAt "前次自動恢復時間"
        +selectStudentIdentity(studentId) Boolean
        +getMyRecords() List~Booking~
        +getMyPointsAndSuspension() PointSummary
    }

    class LibrarianService {
        <<Service>>
        +selectLibrarianIdentity() void "共用館員"
        +queryBookings(date, roomId, timeRange) List~Booking~
        +adjustStudentPoints(studentId, delta, reason) void
        +retryNotifications(notificationIds) void
    }

    class StudyRoom {
        +String id
        +String name "房間名稱"
        +Int capacity "正整數容量"
        +String[] equipmentTags "固定設備標籤"
        +Boolean isActive "是否啟用"
        +createRoom(name, capacity, tags) StudyRoom
        +updateRoom(id, name, capacity, tags) StudyRoom "檢查有效預約"
        +deactivateRoom(id) void "有預約時拒絕"
        +searchAvailableRooms(query) List~StudyRoom~
    }

    class RoomOpenSchedule {
        +String id
        +String roomId
        +Int dayOfWeek "星期幾或特定日期"
        +Int openHour "整點開放起時"
        +Int closeHour "整點開放迄時"
        +updateOpenSchedule(roomId, schedule) void "破壞預約時拒絕"
    }

    class Booking {
        +String id
        +String roomId
        +String requesterId "唯一預約者"
        +DateTime startTime "整點開始時間"
        +DateTime endTime "整點結束時間 1~4hr"
        +BookingStatus status "六種狀態"
        +Boolean agreeToWaitlist "衝突時轉候補意向"
        +DateTime checkedInAt "報到時間"
        +DateTime statusUpdatedAt "狀態變動時間"
        +String statusReason "變動/取消原因"
        +createBooking(data) Booking
        +modifyBooking(newRoomId, newStart, newEnd) Booking "距開始>=3hr"
        +cancelBooking(requesterId) void "已預約須>=3hr; 觸發遞補"
        +checkIn(librarian) void "開始~+10min內"
        +markNoShow() void "逾+10min未報到"
        +completeUsage(isEarly) void "到期或提前結束"
    }

    class BookingStatus {
        <<enumeration>>
        PENDING_CONFIRMATION
        BOOKED
        CHECKED_IN
        CANCELLED
        COMPLETED
        NO_SHOW
    }

    class BookingInvitation {
        +String id
        +String bookingId
        +String inviteeId "受邀學生"
        +String status "PENDING|ACCEPTED|REJECTED"
        +DateTime respondedAt "回覆時間"
        +String reason "拒絕或結束原因"
        +acceptInvitation(inviteeId) void "全員接受後重驗"
        +rejectInvitation(inviteeId, reason) void "一人拒絕整筆取消"
    }

    class WaitlistEntry {
        +String id
        +String roomId "以討論室為單位"
        +String requesterId "候補預約者"
        +String[] participantIds "已接受參與者名單"
        +DateTime startTime "完整開始時間"
        +DateTime endTime "完整結束時間"
        +String status "WAITING|PROMOTED|WITHDRAWN|EXPIRED"
        +String lastSkipReason "暫時未通過原因"
        +DateTime createdAt "依加入時間排序"
        +createWaitlist(data) WaitlistEntry
        +withdrawWaitlist(requesterId) void "遞補前退出"
        +processRoomWaitlistOnCancel(roomId) List~Booking~ "依序整段遞補"
        +expireIfPastStart() void "到達開始時間結案"
    }

    class PenaltyPointItem {
        +String id
        +String studentId
        +String sourceBookingId "來源未到場預約"
        +DateTime occurredAt "處理伺服器時間"
        +Boolean isOffset "是否已抵銷"
        +DateTime offsetAt "抵銷時間"
        +String offsetType "AUTO_DECAY|MANUAL_DEDUCT"
        +applyFifoDecayOrDeduct(studentId) void "每7天消1點或手動FIFO減"
    }

    class PointAdjustmentLog {
        +String id
        +String studentId
        +Int beforePoints "調整前點數"
        +Int afterPoints "調整後點數"
        +Int delta "差額"
        +String reason "原因"
        +DateTime createdAt "異動時間"
    }

    class SuspensionRecord {
        +String id
        +String studentId
        +DateTime startAt "停權起時"
        +DateTime endAt "停權迄時 (+7天或延長)"
        +String reason "啟動或更新原因"
        +Boolean isActive "是否生效中"
        +evaluateAndUpdateSuspension(studentId) void
    }

    class NotificationRecord {
        +String id
        +String recipientId "收件人"
        +String businessEventKey "事件去重唯一識別"
        +String notificationType "通知/提醒類型"
        +String status "PENDING|SENT|FAILED"
        +String content "通知內容"
        +String failureReason "失敗原因"
        +DateTime createdAt "建立時間"
        +DateTime lastAttemptAt "嘗試寄送時間"
        +sendViaMockAdapter() Boolean "去重並模擬寄送"
    }

    class VirtualDevice {
        +String id
        +String roomId
        +Boolean isActivated "開啟/關閉狀態"
        +String lastControlAction "最後控制動作"
        +String triggerReason "觸發原因"
        +DateTime updatedAt "狀態時間"
        +activateByRequester(bookingId, requesterId) void "僅已報到預約者可啟用"
        +deactivateOnEndOrNoShow(bookingId, reason) void "完成或未到場自動關閉"
    }

    class LibrarianAuditLog {
        +String id
        +String actionType "房間/時間/報到/點數/結束/重試"
        +String targetId "相關對象ID"
        +String details "異動摘要"
        +DateTime createdAt "操作時間"
    }

    %% 關聯定義
    Student "1" --> "0..*" Booking : 預約者
    Student "1" --> "0..*" BookingInvitation : 收到邀請/參與
    Student "1" --> "0..*" WaitlistEntry : 候補申請
    Student "1" --> "0..*" PenaltyPointItem : 點數項目
    Student "1" --> "0..*" PointAdjustmentLog : 異動日誌
    Student "1" --> "0..*" SuspensionRecord : 停權紀錄
    Student "1" --> "0..*" NotificationRecord : 接收通知

    StudyRoom "1" --> "0..*" RoomOpenSchedule : 開放時間設定
    StudyRoom "1" --> "0..*" Booking : 房間預約
    StudyRoom "1" --> "0..*" WaitlistEntry : 候補佇列
    StudyRoom "1" --> "1..*" VirtualDevice : 綁定設備

    Booking "1" --> "0..*" BookingInvitation : 包含受邀名單
    Booking --> BookingStatus : 狀態
    LibrarianService ..> LibrarianAuditLog : 寫入操作稽核
```

## 原型程式：agile/app/app.py
```python

import sqlite3
from pathlib import Path
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash
from flask import Flask, render_template, request, session, redirect, url_for
import os

app = Flask(__name__)
CSRFProtect(app)
app.secret_key = os.environ["SECRET_KEY"]

# 資料庫位置
DB_PATH = Path(__file__).resolve().parent / "booking.db"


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
def dashboard():
    if "username" not in session:
        return redirect(url_for("home"))

    if session["role"] == "admin":
        return render_template("admin.html")

    return render_template("student.html")


@app.route("/admin")
def admin_page():
    if "username" not in session:
        return redirect(url_for("home"))

    if session.get("role") != "admin":
        return "沒有權限進入管理員頁面", 403

    return render_template("admin.html")


# 登出功能
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


# 啟動 Flask
if __name__ == "__main__":
    app.run(debug=False)
```

## 原型程式：agile/app/database.py
```python
from werkzeug.security import generate_password_hash
import sqlite3
import os

def init_db():
    conn = sqlite3.connect("agile/app/booking.db")
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL
        )
    """)


   
    users = [
        (
            "student01",
            os.environ["STUDENT_PASSWORD"],
            "student"
        ),
        (
            "admin01",
            os.environ["ADMIN_PASSWORD"],
            "admin"
        )
    ]


    for username, password, role in users:
        cursor.execute(
            "SELECT id FROM users WHERE username = ?",
            (username,)
        )

        if cursor.fetchone() is None:
            cursor.execute(
                """INSERT INTO users
                   (username, password_hash, role)
                   VALUES (?, ?, ?)""",
                (username, generate_password_hash(password), role)
            )


    conn.commit()
    conn.close()

if __name__ == "__main__":
    init_db()
    print("資料庫建立成功！")
```
