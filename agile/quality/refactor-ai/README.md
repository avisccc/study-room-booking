# Code Smell 與 AI 輔助重構紀錄

日期：2026-12-22
基準程式：PR #47，ce5186ba7df438c0361417c6fb77448ed91696d4
核心模組：agile/app/weekly_schedule.py

## Code Smell（重構前）

| Code smell | 程式證據 | 處理方式 |
|---|---|---|
| Long Function | reservation_error 約 88 行，包含時間驗證、房間狀態、開放時段、停權、衝突、額度檢查。 | AI 執行 Extract Function，把連續開放時段判斷獨立。 |
| Magic Literal | cancel_reservation 與 reschedule_reservation 同時使用 timedelta(hours=3)，共同的取消/改期限制。 | 規劃人工 Replace Magic Literal with Constant，待人類在編輯器完成並測試。 |
| Duplicated Code | set_room_status 與 set_room_opening_hours 反覆執行相同的房間存在查詢 SQL。 | 可後續 Extract Function；本次不改動以限制範圍。 |

## AI 重構：Extract Function（提取函式）

將 reservation_error 中查詢開放時段、確認連續覆蓋範圍的區塊提取為 _opening_covers_range()，回傳布林值。呼叫者保留原錯誤訊息與檢查順序。SQL 仍在同一已持鎖交易連線執行，沒有增加資料庫查詢、改動權限或預約規則。原先驗證已確認 slot_date 等於 start.date().isoformat()，故傳遞 day 後轉換成相同的日期字串。

- Before：65 項執行，63 項通過、2 項 PostgreSQL 專屬測試跳過。
- After：65 項執行，63 項通過、2 項 PostgreSQL 專屬測試跳過。
- 使用未修改的原測試套件，獨立 SQLite 暫存資料庫。
- 指令：在 agile/app 執行 python -m unittest discover -s tests -v
- 證據：before-tests.txt / after-tests.txt，及本次 Git commit 的程式差異。
- 限制：未重測真正 PostgreSQL 連線、未合併其他分支；完整整合後須重新驗收。

## AI 使用紀錄（本次）

| 日期 | 工具 | 任務 | 決策及理由 | 時間 |
|---|---|---|---|---|
| 12/22 | ChatGPT | 辨識三項 Code Smell，提案並執行小範圍 Extract Function，保留原測試證據。 | AI 已完成實作及回歸測試；人類尚待檢查差異、接受或拒絕及審查合併。 | 未量化 |

不將 AI 生成的重構冒稱人工重構。人工 Replace Magic Literal with Constant 需要由人類親自修改及執行前後測試，另行保留 Git 差異、測試結果及審查。對話及過往 AI 使用紀錄仍需納入完整期末附錄。
