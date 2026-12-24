# AI 使用紀錄

| 日期 | 誰 | 組別 | 工具 / 模型 | 問了什麼 | 接受 / 否決 | 原因 | 省下 / 多花時間 |
|---|---|---|---|---|---|---|---|
| 2026-11-05 | A | 瀑布 | GPT-6 | 將與 D 討論出來的功能進行更完善且詳細的規劃並撰寫成兩份來源文件 | 部分接受 | 進行方向修正、語句調整，刪除重複冗餘的敘述 | 省下 60 分鐘 |
| 2026-11-10 | C | 瀑布 | Gemini | 依據 SRS.md (v0.1) 生成 UML與追溯表初稿 | 接受 | 產出結構完整且覆蓋 FR-01~FR-49，留白未到階段之欄位 | 省下 120 分鐘 |
| 2026-11-10 | C | 瀑布 | Gemini | 修正 UML 類別圖過度橫向延伸、狀態圖無效換行符號 \n 與循序圖過寬問題 | 接受 | AI 初稿在狀態圖產生無效 \n 且訊息過長造成排版嚴重拉扯，人工檢查後重構版面 | 多花 20 分鐘 |
| 2026-11-11 | A | 瀑布 | Codex | 依全員審查建議檢查並修訂共同假設與需求來源文件 | 部分接受 | 補充免費方案因應、驗證規模、重疊候補測試及被動點數補算；30 分鐘取消範例尚未取得共識，保留原 3 小時規則 | 省下 30 分鐘 |
| 2026-11-11 | A | 瀑布 | Codex | 依第一次正式審查與更新後的來源文件草擬 SRS v1.0 修正 | 接受 | 釐清 FR-40 被動補算規則並同步 SRC-53～56 | 省下 15 分鐘 |
| 2026-11-11 | A | 瀑布 | Codex | 依全員審查建議檢查並修訂兩份來源文件 | 接受 | 修訂結果符合組員的建議，沒有與其他既有規則衝突 | 省下 30 分鐘 |
| 2026-12-18 | A | 瀑布 | Codex | 盤點最新版 repo，將共同來源、SRS v1.1、現行 SDS、UML v3、追溯表、測試計畫及實作分工對齊帳密登入與 Flask／PostgreSQL／Vercel | 接受 | 保留 HW5 歷史成果與既有業務編號；修正已知設計矛盾 | 省下 60 分鐘 |
| 2026-12-23 | C | 瀑布 | Gemini | 依 SRS v1.1 建立 `waterfall/app/` 的 Python/Flask 骨架、SQLAlchemy 模型、Alembic 遷移、`seed.py`、煙霧測試與 6 個共用服務介面，並對齊 `SDS.md` 與 `class-diagram-v3.mmd` | 部分接受 | 人工修正放錯資料夾的檔案、`README.md` 與 `.gitignore`；對照現行 `SDS.md`／`class-diagram-v3.mmd` 補齊 `BookingParticipant`、`WaitlistParticipant`、未到場唯一鍵、`SuspensionRecord` 解除欄、`LibrarianAuditLog` 欄位、移除冗餘 `current_points`，並調整 `auth_service`／`notification_service` 介面與 `SDS.md` SOUP 表 | 省下約 100 分鐘 |
| 2026-12-24 | C | 瀑布 | Gemini | 實作 PR 2（`time_utils`、`auth_service`、`room_service`、登入登出與房間管理路由／模板及測試） | 部分接受 | 實測 `pytest` 抓出 `SESSION_COOKIE_NAME` 與 Flask 內建 session cookie 撞名導致登入 token 被覆蓋（`/api/auth/me` 回 401），改用獨立 `AUTH_COOKIE_NAME` 後 13 項測試全數通過 | 省下約 100 分鐘 |