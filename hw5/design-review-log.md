# AI Design-Review Log（SDS 附錄 A）

- AI 工具：另開的 AI 對話（與協助撰寫設計的 AI 分開，避免自己審自己）
- 審查日期：2026-12-07
- Prompt：`hw5/ai-review-prompt.md`
- AI 完整輸出：`hw5/ai-review-transcript.md`

| # | Agent suggestion | Principle | Decision | Reason | Evidence |
|---|---|---|---|---|---|
| 1 | BookingService 改成送出 domain event（BookingCancelled 等），由 4 個 handler 處理遞補、記點、關設備、通知 | SRP / DIP / coupling | **Reject** | 事件匯流排對約 8 個模組的課程專案太重（KISS／YAGNI）：取消一筆預約要追 4 個 handler 才知道發生什麼事，除錯和讀程式都更難。我們保留 BookingService 直接呼叫，只採用 AI 提到的窄介面 `BookingCommands.createFromWaitlist()`，避免 WaitlistService 繞過預約規則直接寫 Booking 表 | 類別圖 v2：WaitlistService → BookingCommands（單向） |
| 2 | 「可否預約」規則集中到 `AvailabilityPolicy` 與 `TimeSlot`，並加 DB exclusion constraint | Cohesion / SRP / DRY | **Accept** | 同一組規則（開放時間、整點、1–4 小時、重疊、停權、容量）在 5 處各寫一次，只要一處漏掉 PENDING_CONFIRMATION 就會重複預約。集中後也能直接產出錯誤原因（SRS 要求回傳原因）。DB constraint 防兩人同時送出的 race condition | 類別圖 v2 新增 AvailabilityPolicy、TimeSlot；測試 `availabilityPolicy_backToBackAllowed_overlapRejected_includingPending`（待實作） |
| 3 | 被動逾期處理集中成單一、可重複執行的 `StateReconciler` | Cohesion / information hiding | **Accept** | 正好補強設計決策 D3：沒有排程時，每支 API 都要記得先補算，漏一支就會錯記點或停權擋錯人。集中成一個深模組，順序固定，且以條件更新避免重複記點 | SDS D3 更新；類別圖 v2 新增 StateReconciler |
| 4 | 每個模組只能用自己的 Repository，跨模組改用窄介面，並用 lint 禁止 import Prisma；刪除 `Student.currentPoints` | Information hiding / common coupling | **部分接受** | 接受刪除 `Student.currentPoints/lastAutoDecayAt`：它和 PenaltyPointItem 是兩個真相來源，會對不上（符合 D4）。拒絕「每模組 Repository＋lint 規則」：Prisma 本身已是型別安全的資料存取層，再包一層 Repository 對課程規模成本大於效益；改以 code review 規則「只能由擁有該資料的服務寫入」代替 | 類別圖 v2：Student 移除 currentPoints；點數改由 `PenaltyService.getPointSummary()` 計算 |
| 5 | 注入 `Clock`；開放時間固定用 Asia/Taipei 計算；規則常數集中到 `BookingRules` | DIP | **Accept** | 這是會真的出錯的 bug：Vercel 伺服器為 UTC，直接用 `getDay()/getHours()` 會讓開放時間偏 8 小時。注入 Clock 也讓「3 小時」「+10 分鐘」「7 天」等邊界可以寫穩定的測試 | 類別圖 v2 新增 Clock、CampusTime；測試 `openSchedule_usesTaipeiTime_notServerTime`（待實作） |
| 6 | 實體欄位改 private、狀態轉換寫在 Booking 方法上；狀態字串改 enum；集合操作搬到 service | Information hiding / cohesion / SRP | **部分接受** | 接受：狀態改 enum（InvitationStatus 等）、合法轉換表 `ALLOWED_TRANSITIONS`、`createRoom`/`searchAvailableRooms`/`processRoomWaitlistOnCancel` 搬到 service（和 D1 一致）。拒絕：把欄位改 private、狀態方法放回 Booking。這和 D1「資料類別只存資料、規則在服務層」衝突；Prisma 回傳的是純資料物件，硬包成 private 會多一層轉換。轉換表改放在 BookingService 內檢查 | 類別圖 v2；測試 `booking_transitionTable_rejectsIllegalTransitions`（待實作） |
| 7 | 定義 `MailTransport` 契約（不丟例外，回傳 SendResult）；去重改用 DB unique；NotificationRecord 只保留 markSent/markFailed | DIP / OCP / SRP / LSP | **Accept** | 和設計決策 D2 方向相同，且指出我們沒想到的 LSP 問題：Mock 永遠成功，真的寄信會失敗或逾時，用 Mock 測過的流程換成真實作可能壞掉。DB unique 也解決兩個請求同時寄送的重複通知 | 類別圖 v2：NotificationSender → MailTransport |
| 8 | VirtualDevice 只提供 `setPower()`；「只有已報到的預約者能開設備」搬到 BookingService | Coupling / SRP / DIP | **Accept** | 目前設備模組要查 Booking，BookingService 又呼叫設備，是雙向耦合。權限屬於預約規則，放回 BookingService 後，設備只是單純的 adapter，日後換真實硬體只要換 gateway | 類別圖 v2：DeviceController → DeviceGateway.setPower |
| 9 | LibrarianService 拆成 4 個館員介面，稽核改用 `audited()` 包裝函式 | ISP / SRP | **Reject** | 本系統只有一個共用館員身分、一個館員頁面，所有方法都由同一個呼叫者使用，ISP 要避免的「客戶被迫依賴用不到的方法」並不存在；拆成 4 個介面只增加檔案數（YAGNI）。我們保留一個 LibrarianService，但它的點數調整一律委派給 `PenaltyService.adjustManually()`，不自己改點數 | 類別圖 v2：LibrarianService ..> PenaltyService |
| 10 | Flask 原型：DB 路徑只定義一次（config.py，可用環境變數覆寫）；身分改學號選擇；角色檢查改 `@require_role` | Information hiding / SRP / coupling | **Accept**（實作） | 我們確認這是真的 bug：`app.py` 用 `Path(__file__)` 找資料庫，`database.py` 卻用相對於工作目錄的 `"agile/app/booking.db"`，在 `agile/app/` 裡執行 `init_db` 會失敗或建到別的檔案。修改範圍小，選為本次實作並寫單元測試的項目 | 已實作：新增 `agile/app/config.py`（`get_db_path()`），`app.py`、`database.py` 改用它；角色檢查改用 `@require_role`。身分模型改為學號選擇留給 Next.js 正式版。測試 `agile/app/tests/test_db_path.py` 4 項全過（截圖：`reports/screenshots/hw5-pytest.png`）；改回舊版 `database.py` 時測試失敗，證明能抓到回歸。Commit：`df5ee59` |

## 統計

| 項目 | 數量 | 門檻 |
|---|---|---|
| 記錄的建議 | 10 | ≥ 8 ✅ |
| Accept | 6（#2、#3、#5、#7、#8、#10） | ≥ 2 ✅ |
| Reject | 2（#1、#9） | ≥ 2 ✅ |
| 部分接受 | 2（#4、#6） | — |
| 已實作並測試 | #10 | ≥ 1 ✅ |

## 觀察（可放進報告）

- 10 條中有 8 條提到 SRP 或內聚（#1、#2、#3、#6、#7、#8、#9、#10），AI 很擅長找這類問題，和 Part C 第 3 篇論文「LLM 抓 SRP 很準」的結論一致。
- AI 的建議傾向「更多抽象」（event bus、4 個介面、每模組 Repository）。我們拒絕的理由多半是 KISS／YAGNI：對這個規模，抽象的成本大於好處。
- #6 的建議（狀態方法放在 Booking 上）和我們的設計決策 D1 互相衝突。AI 不知道我們已經做過這個取捨，所以由團隊判斷。
