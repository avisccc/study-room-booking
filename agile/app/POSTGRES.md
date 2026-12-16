# 敏捷組資料庫切換

在 agile/app 執行。先停止本機 Flask，備份 booking.db，保留舊分支。
請使用敏捷組專用的空 PostgreSQL 資料庫。不要在共用或正式資料庫執行測試。
連線網址和密碼都不要提交到 Git、聊天或截圖。

## PowerShell

用 Python 3.11 以上版本，在已啟用的虛擬環境安裝相依套件。以下每一步成功後再繼續。

```powershell
python -m pip install -r requirements.txt
function Read-PrivateSetting($prompt) {
    (New-Object System.Net.NetworkCredential('', (Read-Host $prompt -AsSecureString))).Password
}
$env:DATABASE_URL = Read-PrivateSetting '輸入 PostgreSQL 連線網址'
$env:SECRET_KEY = Read-PrivateSetting '輸入 Flask 金鑰'
```

網址使用 postgresql:// 格式，保留服務提供者要求的 SSL 設定。
選以下其中一種方式初始化。正式環境只執行一次，避免多人同時操作。

### 搬移舊資料

確認來源包含 users、schedule_slots、room_status、reservations 及 cancelled_at 欄位。
匯入器以唯讀模式開啟來源，保留使用者、密碼雜湊、取消紀錄與編號。
若目標已有任何一筆上述資料，匯入會停止。失敗時可能留下空表。
切換前核對筆數與帳號，並測試預約及取消。

```powershell
python migrate_booking.py .\booking.db
```

### 全新示範庫

```powershell
$env:STUDENT_PASSWORD = Read-PrivateSetting '學生初始密碼'
$env:ADMIN_PASSWORD = Read-PrivateSetting '館員初始密碼'
python database.py
python weekly_schedule.py --demo
```

### 啟動和測試

```powershell
python -m flask --app app run
```

另開終端機測試。未設定 TEST_DATABASE_URL 時預設測試 SQLite。
PostgreSQL 測試使用獨立直連測試庫，需允許建立 schema 並支援 search_path。
先在該終端機定義上方 Read-PrivateSetting，再執行以下指令。

```powershell
$env:TEST_DATABASE_URL = Read-PrivateSetting '測試專用 PostgreSQL 直連網址'
python -m unittest discover -s tests -v
```

本機移除 DATABASE_URL 並重啟即可回 SQLite。切換後的新資料不會自動同步。
Vercel 需另外設定 DATABASE_URL 和 SECRET_KEY。此補丁不包含部署。
