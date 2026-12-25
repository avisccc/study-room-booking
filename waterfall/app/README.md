# 討論室預約系統（Waterfall 組）

學生查詢、預約討論室，館員管理房間、報到與違規點數的網站。

技術：Python、Flask、PostgreSQL（Neon）、Vercel。與敏捷組各用獨立的程式、資料庫和部署。

> 標示【待確認】的內容無法只從 repo 判斷，請負責部署的組員核對。

## 目錄

| 路徑 | 內容 |
|---|---|
| `app/` | 主程式：`models/` 資料表、`services/` 業務規則、`routes/` 頁面與 API、`templates/` 畫面 |
| `api/index.py` | Vercel 部署入口 |
| `run.py` | 本機啟動入口 |
| `migrations/` | 資料庫遷移 |
| `seed.py` | 建立測試帳號、討論室與設備 |
| `tests/` | 自動測試 |

## 本機啟動

以下使用 Windows PowerShell，並在 repo 根目錄開始。已用 Python 3.12 驗證；最低版本【待確認】。

### 1. 建立虛擬環境並安裝套件

```powershell
cd waterfall/app
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### 2. 設定環境變數

```powershell
Copy-Item .env.example .env
```

打開 `.env` 填入自己的值。`.env` 已被 Git 忽略，**不可提交**。

| 名稱 | 必填 | 用途 |
|---|---|---|
| `DATABASE_URL` | 是 | PostgreSQL 連線字串。開頭請用 `postgresql+psycopg://`，以使用專案安裝的 psycopg 3。未設定時會改用本機 SQLite |
| `SECRET_KEY` | 正式環境必填 | 保護 Session 與 CSRF 的隨機字串。正式環境未設定時無法啟動 |
| `SEED_STUDENT_PASSWORD` | 執行 `seed.py` 時 | 測試學生的密碼 |
| `SEED_LIBRARIAN_PASSWORD` | 執行 `seed.py` 時 | 館員帳號的密碼 |
| `MOCK_MAIL_FORCE_FAIL` | 否 | 設為 `true` 時模擬寄信失敗，預設 `false` |
| `APP_ENV` | 否 | 設為 `production` 時套用正式環境檢查 |
| `SESSION_COOKIE_SECURE` | 否 | 是否只在 HTTPS 傳送 Cookie。在 Vercel 預設開啟，本機預設關閉 |
| `SESSION_TTL_HOURS` | 否 | 登入有效時數，預設 12 |
| `AUTH_COOKIE_NAME` | 否 | 登入 Cookie 名稱，預設 `waterfall_auth` |

產生 `SECRET_KEY`：

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

### 3. 建立資料表與測試資料

執行前先確認 `.env` 的 `DATABASE_URL` 是開發用資料庫，不是正式資料庫。

```powershell
python -m flask --app run db upgrade
python -c "from dotenv import load_dotenv; load_dotenv('.env'); import seed; seed.main()"
```

第二行會先讀取 `.env` 再建立資料。請不要直接執行 `python seed.py`：它不會讀到 `.env` 的 `DATABASE_URL`，會改連本機 SQLite。

`seed.py` 會建立以下資料，已存在的不會重複建立：

- 館員帳號 `librarian`
- 學生帳號 `B11300001`～`B11300005`，包含有點數和停權中的帳號
- 討論室 R101、R102、R201、R202，每天開放 08:00–22:00

### 4. 啟動

```powershell
python -m flask --app run run --debug
```

開啟 <http://127.0.0.1:5000/login>。<http://127.0.0.1:5000/health> 顯示 `"status": "ok"` 代表網站已啟動，但不代表資料庫連線正常。

請不要用 `python run.py`，原因與 `seed.py` 相同。

## 資料庫遷移

修改 `app/models/` 後：

```powershell
python -m flask --app run db migrate -m "說明這次的修改"
python -m flask --app run db upgrade
```

`migrate` 自動產生的檔案須先人工檢查，再執行 `upgrade` 並提交。`python -m flask --app run db current` 可查看目前版本。

## 測試

```powershell
python -m pytest
```

一般測試使用記憶體 SQLite，不會連到 `.env` 的資料庫。並發測試需要 PostgreSQL，未設定時會略過。

執行並發測試時，請準備一個**測試專用**的 PostgreSQL，只在目前的終端機設定位址：

```powershell
$env:WATERFALL_TEST_POSTGRES_URL = "<測試專用資料庫的連線字串>"
python -m pytest
python -m pytest --system-postgres
Remove-Item Env:WATERFALL_TEST_POSTGRES_URL
```

- 不可使用正式的 Neon 資料庫。
- 測試會建立 `test_booking_` 開頭的 schema，結束後刪除。
- `--system-postgres` 讓整合測試也改用 PostgreSQL。
- 若要平行執行，另外安裝 `pytest-xdist`，再加上 `-n 4`。

## 部署到 Vercel

瀑布組使用自己的 Vercel 專案和 Neon 資料庫，不可與敏捷組共用。以下設定整理自 PR #64、#65。

1. 在 Vercel 建立專案並連接這個 repo。
2. **Root Directory** 設為 `waterfall/app`。
3. Framework 由 Vercel 自動偵測為 Flask。不要加入 `vercel.json` 的 rewrite，否則所有頁面會回傳 404。
4. 在 Production 環境變數設定以下名稱，值不可寫入 repo：

   | 名稱 | 設定 |
   |---|---|
   | `DATABASE_URL` | Neon 的 Pooled 連線字串，開頭改為 `postgresql+psycopg://`，保留 `?sslmode=require` |
   | `SECRET_KEY` | 獨立的隨機字串，不與本機相同 |
   | `APP_ENV` | `production` |
   | `SESSION_COOKIE_SECURE` | `true` |
   | `MOCK_MAIL_FORCE_FAIL` | `false` |

5. Vercel 不會自動更新資料表。有新的遷移時，部署前先由負責人在本機將 `DATABASE_URL` 指向正式資料庫，再執行 `python -m flask --app run db upgrade`。完成後改回開發資料庫。
6. 部署後依序檢查：
   - `/health` 回傳 200
   - `/login` 能顯示，學生和館員都能登入
   - `/rooms` 能列出討論室，代表資料庫連線正常

【待確認】

- 正式網址。PR #65 使用過暫時測試網址，根目錄 README 仍寫「待部署」。
- 合併到 `main` 後是否自動部署。
- Vercel 使用的 Python 版本，repo 沒有指定。
- 執行遷移應使用 Neon 的 Pooled 或 Direct 連線字串。
- 正式資料庫的初始帳號由誰建立、密碼由誰保管。
