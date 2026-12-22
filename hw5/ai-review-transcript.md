# 討論室預約系統：設計審查（10 個問題）

以下按嚴重程度排列。前五項可能造成錯誤的預約、點數或停權結果，第六到第九項會讓日後的修改變貴，最後一項是 Flask 原型的問題。

---

## 1. BookingService 直接呼叫四個模組，而且和 WaitlistService 形成循環

- **Element**：`BookingService` 的 `cancelBooking`、`markNoShow`、`completeUsage`。它直接呼叫 `WaitlistService`、`PenaltyService`、`NotificationSender` 和 `DeviceController`。
- **Principle**：SRP、DIP、高耦合（它直接依賴另外 4 個模組）。
- **Why it matters**：預約狀態改變後要做的事每多一件（例如統計、另一種通知），就得改一次 BookingService。測一個「取消」也要 mock 4 個服務。更大的問題是遞補：遞補成功時 WaitlistService 必須建立 Booking。
  - 如果它呼叫 BookingService，就會形成 BS → WS → BS 的循環依賴。
  - 如果它不呼叫，就只能自己寫 Booking 表，繞過預約規則（見 #2、#4）。
- **Concrete change**：
  - 新增 `BookingEvent` 型別，包含 `BookingCancelled | BookingNoShow | BookingEnded | BookingCheckedIn`。每個事件帶 `bookingId`、`roomId`、`slot`、`requesterId`、`occurredAt`。
  - 新增介面 `DomainEventPublisher { publish(e: BookingEvent, tx: Tx): Promise<void> }`。BookingService 只依賴這個介面。
  - 由下列 handler 接收事件：
    - `WaitlistPromotionHandler`：處理 Cancelled。
    - `NoShowPenaltyHandler`：處理 NoShow。
    - `DeviceShutdownHandler`：處理 NoShow 和 Ended。
    - `BookingNotificationHandler`：處理所有事件。
  - 事件要在同一個 Prisma `$transaction` 內同步送出，因為系統沒有背景排程。通知只先寫入 `NotificationRecord(PENDING)`，當作 outbox。
  - 遞補時，WaitlistService 呼叫 `BookingCommands.createFromWaitlist(entry, tx)`。這是 BookingService 對外的窄介面，依賴方向因此只剩 WS → BookingCommands。
- **Unit test**：`cancelBooking_publishesBookingCancelled_andDoesNotCallOtherServices`
  1. 用 `FakeEventPublisher`、`InMemoryBookingRepository`、`FixedClock(10:00)` 建立 BookingService。建構子不再接收 WaitlistService。
  2. 建立一筆 14:00–16:00 的 BOOKED 預約，再呼叫 `cancelBooking(id, requesterId)`。
  3. **預期**：預約變成 CANCELLED；publisher 只收到 1 個 `BookingCancelled`，且 roomId 和時段都正確。

## 2. 「這個時段能不能預約」的規則分散在 5 個地方

- **Element**：`Booking.createBooking/modifyBooking`、`BookingInvitation.acceptInvitation`（全員接受後重新驗證）、`WaitlistEntry.processRoomWaitlistOnCancel`、`StudyRoom.searchAvailableRooms`、`RoomOpenSchedule.updateOpenSchedule`。
- **Principle**：內聚、SRP、DRY。
- **Why it matters**：「可預約」包含好幾個條件：
  - 在開放時間內、整點開始、長度 1–4 小時。
  - 不和 PENDING_CONFIRMATION、BOOKED、CHECKED_IN 的預約重疊。
  - 預約者和所有參與者都沒有停權，參與者也沒有其他重疊的預約。
  - 人數不超過容量。

  同一組規則寫了五份。只要有一份漏掉 PENDING_CONFIRMATION，或把 `<` 寫成 `<=`，就會出現重複預約，或是「查得到但訂不到」。另外，兩個人同時送出時，只靠應用層檢查會有 race condition。
- **Concrete change**：
  - 新增 value object `TimeSlot.create(start, end)`，檢查整點和 1–4 小時。`overlaps()` 用半開區間 `[start, end)` 判斷。
  - 新增 `AvailabilityPolicy.check({roomId, slot, participantIds, excludeBookingId?}, now): AvailabilityResult`。回傳 `{ok:true}` 或 `{ok:false, reasons: AvailabilityReason[]}`，reasons 例如 `ROOM_CLOSED`、`OVERLAP`、`SUSPENDED`、`OVER_CAPACITY`。
    - API 直接用 reasons 回傳錯誤原因。
    - `WaitlistEntry.lastSkipReason` 也改用這些 reasons。
  - 上面 5 個地方全部改成呼叫 AvailabilityPolicy。
  - 在資料庫再加一道防線：PostgreSQL 的 `EXCLUDE USING gist (room_id WITH =, tsrange(start_time, end_time) WITH &&) WHERE (status IN (...))`。這需要 `btree_gist` 擴充，要用 raw SQL migration 加入。
- **Unit test**：`availabilityPolicy_backToBackAllowed_overlapRejected_includingPending`
  1. 先建立一筆 BOOKED 預約，時段 10:00–12:00。
  2. 檢查 12:00–14:00，再檢查 11:00–13:00。
  3. 把既有預約改成 PENDING_CONFIRMATION，再檢查一次 11:00–13:00。
  4. **預期**：12:00–14:00 回傳 ok；兩次 11:00–13:00 都回傳 `OVERLAP`。

## 3. 被動逾期處理沒有單一入口

- **Element**：`Booking.markNoShow`、`Booking.completeUsage`、`WaitlistEntry.expireIfPastStart`、`PenaltyPointItem.applyFifoDecayOrDeduct`（每 7 天恢復）、`SuspensionRecord.evaluateAndUpdateSuspension`、`VirtualDevice.deactivateOnEndOrNoShow`。
- **Principle**：內聚、資訊隱藏。目前每個呼叫端都得自己知道要先補算哪些狀態、照什麼順序補。
- **Why it matters**：沒有排程時，每支 API 都得記得先補算過期狀態。
  - 漏掉一支：停權該解除了卻還擋人，或是未到場沒有記點。
  - 順序錯了：先判斷停權才記點，會漏掉一次停權。
  - 兩個請求同時補算：同一次未到場會被重複記點。
- **Concrete change**：
  - 新增 `StateReconciler.reconcile(scope: {studentIds?, roomIds?}, now, tx)`，依固定順序執行：
    1. BOOKED 且超過開始時間 +10 分鐘 → NO_SHOW。
    2. CHECKED_IN 且超過結束時間 → COMPLETED。
    3. PENDING_CONFIRMATION 且超過開始時間 → CANCELLED。
    4. WAITING 且超過開始時間 → EXPIRED。
    5. 送出事件（記點、關設備）。
    6. 計算 7 天點數恢復。
    7. 重新計算停權。
  - API 層統一用 `withReconciledState(handler)` 包住，各個 service 不再自己呼叫 `expire*`。
  - 確保可以重複執行：
    - 用條件更新 `updateMany({where:{id, status:'BOOKED'}, data:{status:'NO_SHOW'}})`。如果 `count === 0` 就不送事件。
    - `PenaltyPointItem.sourceBookingId` 加 unique 限制。
- **Unit test**：`reconcile_isIdempotent_noShowPenalizedOnce`
  1. 設定 `FixedClock` 為 10:11。建立一筆 10:00–12:00 的 BOOKED 預約，學生目前 0 點。
  2. 連續呼叫 `reconcile` 兩次。
  3. **預期**：預約變成 NO_SHOW；PenaltyPointItem 只有 1 筆；`FakeDeviceGateway` 只收到 1 次關閉；第二次呼叫沒有產生任何新事件。

## 4. 所有服務共用同一個 Prisma Client，模組沒有自己的資料

- **Element**：資料存取層（BS、IS、WS、RS、PS、LS、NS、DC 全部直接連到 Repo），以及 `Student.currentPoints`、`Student.lastAutoDecayAt`。
- **Principle**：資訊隱藏、共用資料耦合（common coupling）。
- **Why it matters**：架構圖上畫出來的依賴和實際的依賴不一樣。
  - RoomService 在圖上不依賴 BookingService，但 `deactivateRoom` 要「有預約時拒絕」，實作時一定會直接查 Booking 表。
  - InvitationService 要「一人拒絕整筆取消」，實作時一定會直接改 `Booking.status`。
  - LibrarianService 調整點數時，可能直接改 `Student.currentPoints`。

  後果有三個：
  - 改 Booking 的 schema 會同時打壞好幾個模組。
  - 取消時應該做的事（記錄原因、通知、遞補）會被繞過。
  - `Student.currentPoints` 和 `PenaltyPointItem` 是兩個真相來源，遲早會對不上。
- **Concrete change**：
  - 每個模組只匯出 service 介面。Prisma model 只能由擁有它的模組的 `*Repository` 使用，例如 `BookingRepository`、`PenaltyRepository`。
  - 跨模組的需求改用窄介面：
    - `BookingQueries.hasActiveBookingsInRoom(roomId, from)`
    - `BookingQueries.wouldBreakBookings(roomId, newSchedule)`
    - InvitationService 改成呼叫 `BookingCommands.cancel(bookingId, reason)`。
  - 刪掉 `Student.currentPoints/lastAutoDecayAt`，改用 `PenaltyService.getPointSummary(studentId, now)`，從尚未抵銷的 PenaltyPointItem 計算。如果為了效能要保留快取欄位，就只能由 PenaltyService 在同一個交易裡寫入。
  - 用 dependency-cruiser 或 ESLint 的 `no-restricted-imports`，禁止在 repository 以外的地方 import `@prisma/client`。
- **Unit test**：`deactivateRoom_rejected_whenBookingQueriesReportsActiveBooking`
  1. 用 stub 版的 `BookingQueries`（`hasActiveBookingsInRoom` 回傳 true）和 `InMemoryRoomRepository` 建立 RoomService，不提供 Prisma。
  2. 呼叫 `deactivateRoom(roomId)`。
  3. **預期**：丟出 `RoomHasActiveBookingsError`，`room.isActive` 仍然是 true。這個測試能在沒有資料庫的情況下跑，本身就證明依賴已經隔開了。

## 5. 時間依賴沒有抽象，時區也會出錯

- **Element**：Booking 的 ≥3 小時和 +10 分鐘規則；PenaltyPointItem 的每 7 天恢復和 `occurredAt`（伺服器時間）；RoomOpenSchedule 的 `dayOfWeek`、`openHour`、`closeHour`；`WaitlistEntry.expireIfPastStart`。
- **Principle**：DIP。高階的業務規則直接依賴 `new Date()`。
- **Why it matters**：
  - 核心規則全部和「現在」有關。直接用系統時間的話，邊界情況就寫不出穩定的測試。
  - Vercel 的伺服器預設使用 UTC。如果用 `getDay()` 或 `getHours()` 判斷開放時間，台北時間週一 07:00 會被當成週日 23:00，整個開放時間會偏 8 小時。
- **Concrete change**：
  - 新增 `interface Clock { now(): Date }`，實作 `SystemClock` 和測試用的 `FixedClock`，從各 service 的建構子注入。
  - 新增 `CampusTime.toLocal(date): {dayOfWeek, hour}`，固定使用 `Asia/Taipei`（用 `Intl.DateTimeFormat` 或 date-fns-tz）。RoomOpenSchedule 只能透過它判斷時間。
  - 規則常數集中在一處：`BookingRules = { MODIFY_CUTOFF_HOURS: 3, CHECKIN_GRACE_MIN: 10, MIN_HOURS: 1, MAX_HOURS: 4, DECAY_DAYS: 7 }`。
- **Unit test**：`openSchedule_usesTaipeiTime_notServerTime`
  1. 在 `TZ=UTC` 環境執行。開放時間設為週一 08:00–22:00。
  2. 把 `FixedClock` 設為 `2026-12-07T00:00:00Z`（台北週一 08:00），查詢 08:00–10:00 的可用房間。
  3. 再改設為 `2026-12-06T23:00:00Z`（台北週一 07:00），查詢 07:00–08:00。
  4. **預期**：第一次查詢找得到房間；第二次回傳 `ROOM_CLOSED`。

## 6. 實體欄位全部 public、狀態用字串，還把服務操作放在實體上

- **Element**：
  - 類別圖上所有實體的欄位都是 `+`（public）。
  - `BookingInvitation.status`、`WaitlistEntry.status`、`NotificationRecord.status` 用 String。
  - `StudyRoom.createRoom` 和 `searchAvailableRooms`、`WaitlistEntry.processRoomWaitlistOnCancel(roomId)`、`Student.selectStudentIdentity`、`Booking.completeUsage(isEarly)`。
- **Principle**：資訊隱藏、內聚、SRP。
- **Why it matters**：
  - 任何程式都能直接寫 `booking.status = 'COMPLETED'`，六種狀態的狀態機只存在於文件上。
  - 字串狀態打錯字（例如 `'WATING'`），編譯器抓不到。
  - 有些方法放錯類別：
    - `processRoomWaitlistOnCancel(roomId)` 處理的是整個房間的候補佇列，卻放在單一 WaitlistEntry 上。
    - `StudyRoom.createRoom` 必須先有一個房間才能建立房間。
    - `Student.selectStudentIdentity` 讓實體負責身分驗證。
- **Concrete change**：
  - Booking 的欄位改成 private。狀態只能透過 `confirm()`、`checkIn(at)`、`cancel(reason, at)`、`markNoShow(at)`、`complete(at)`、`endEarly(at, by)` 改變。最後兩個方法取代原本的布林參數 `isEarly`。
  - 內部用 `ALLOWED_TRANSITIONS: Record<BookingStatus, BookingStatus[]>` 檢查，不合法的轉換丟出 `InvalidTransitionError`。
  - 新增 enum `InvitationStatus`、`WaitlistStatus`、`NotificationStatus`，Prisma schema 也改用 `enum`。
  - 方法搬家：
    - `createRoom` 和 `searchAvailableRooms` → `RoomService`
    - `processRoomWaitlistOnCancel` → `WaitlistService.promoteFor(roomId, slot)`
    - `selectStudentIdentity` → `IdentityService.selectStudent(studentId)`
- **Unit test**：`booking_transitionTable_rejectsIllegalTransitions`（表格驅動）
  1. 對 6×6 的狀態組合，各建立一筆 Booking 並嘗試轉換。
  2. **預期**：只有以下轉換會成功，其他全部丟出 `InvalidTransitionError`（例如 CHECKED_IN → CANCELLED）：
     - PENDING_CONFIRMATION → BOOKED 或 CANCELLED
     - BOOKED → CHECKED_IN、CANCELLED 或 NO_SHOW
     - CHECKED_IN → COMPLETED

     這個允許清單請依你們的規格確認。

## 7. NotificationRecord 綁死 Mock adapter，NotificationSender 職責過多

- **Element**：`NotificationRecord.sendViaMockAdapter()`；`NotificationSender` 同時負責去重、寄送、重試和寫入資料庫。
- **Principle**：DIP、OCP、SRP、LSP。
- **Why it matters**：
  - 方法名稱直接寫死 Mock。日後換成真的 SMTP 或 SendGrid，就得改實體和所有呼叫的地方。
  - 回傳 Boolean 沒有說清楚失敗時會怎樣。Mock 永遠回傳 true，真的寄送卻可能丟出例外或逾時。用 Mock 測過的流程，換成真實作就可能壞掉，這就是違反 LSP。
  - 去重只靠程式判斷，兩個請求同時進來還是會重複寄送。
- **Concrete change**：
  - 新增 `interface MailTransport { send(msg: OutgoingMail): Promise<SendResult> }`，其中 `SendResult = {ok:true} | {ok:false; retryable:boolean; reason:string}`。
  - 契約：實作不能丟出例外，逾時也要轉成 `SendResult`。實作有 `MockMailTransport`（可以設定成失敗），日後再加 `SmtpMailTransport`。
  - 新增 `NotificationService`，提供：
    - `enqueue(recipientId, type, businessEventKey, content)`：靠資料庫的 unique `(businessEventKey, recipientId)` 去重。
    - `dispatch(id)`
    - `retry(ids)`
  - NotificationRecord 只保留 `markSent(at)` 和 `markFailed(reason, at)`。
- **Unit test**：`enqueue_sameEventKeyTwice_sendsOnce_andFailureIsRecordedNotThrown`
  1. 用相同的 `businessEventKey` 呼叫 `enqueue` 兩次，再呼叫 `dispatch`。
  2. 把 `MockMailTransport` 設成回傳 `{ok:false, retryable:true}`。
  3. 呼叫 `retry`，這次讓 transport 回傳成功。
  4. **預期**：
     - NotificationRecord 只有 1 筆，`send` 只被呼叫 1 次。
     - 第一次失敗沒有丟出例外，狀態變成 FAILED，並寫入 `failureReason`。
     - retry 之後狀態變成 SENT。

  另外建議用 `describe.each([...所有 MailTransport 實作])` 寫一組共用的契約測試，確保每個實作都遵守同樣的規則。

## 8. VirtualDevice 知道預約規則

- **Element**：`VirtualDevice.activateByRequester(bookingId, requesterId)`、`deactivateOnEndOrNoShow(bookingId, reason)`，以及 DeviceController 直接連到 Repo。
- **Principle**：耦合、SRP、DIP。
- **Why it matters**：「只有已報到的預約者能開設備」是預約規則，放在設備模組裡就得去查 Booking。這樣設備依賴預約，BookingService 又依賴 DeviceController，變成雙向耦合。日後換成真的 IoT 設備時，要重寫的就不只是 adapter，連規則也得重寫。
- **Concrete change**：
  - 新增 `interface DeviceGateway { setPower(roomId: string, on: boolean, reason: DeviceReason): Promise<void> }`。`VirtualDeviceGateway` 只負責記錄狀態。
  - 權限檢查搬到 `BookingService.activateRoomDevices(bookingId, actorId)`。它要確認預約是 CHECKED_IN、操作者是預約者本人、現在時間在預約時段內，三項都符合才呼叫 gateway。
  - 關閉設備交給 #1 的 `DeviceShutdownHandler`。
- **Unit test**：`activateRoomDevices_onlyCheckedInRequester`
  1. 準備 `FakeDeviceGateway`，建立一筆還沒報到的 BOOKED 預約。
  2. 依序執行：預約者在報到前呼叫；報到後由受邀者呼叫；再由預約者呼叫。
  3. **預期**：
     - 報到前呼叫 → `NotCheckedInError`
     - 受邀者呼叫 → `NotRequesterError`
     - 預約者呼叫 → 成功
     - `setPower(roomId, true)` 總共只被呼叫 1 次。

## 9. LibrarianService 介面太胖，還繞過領域服務

- **Element**：`LibrarianService`（`selectLibrarianIdentity`、`queryBookings`、`adjustStudentPoints`、`retryNotifications`，以及房間、開放時間、報到、結束等操作），和 `LibrarianAuditLog`。
- **Principle**：ISP、SRP。
- **Why it matters**：
  - 館員頁面的每個區塊只用到一兩個方法，卻要依賴整個服務。
  - 它同時管身分、查詢、點數、通知和稽核，任何一個模組改規則都可能要動到它。
  - 如果 `adjustStudentPoints` 自己改點數，就會和 PenaltyService 的 FIFO 抵銷規則分岔。
  - 稽核紀錄如果每個方法各自手寫，漏寫一個就少一筆紀錄。
- **Concrete change**：
  - 拆成四個介面：`LibrarianRoomAdmin`、`LibrarianBookingDesk`（query、checkIn、endBooking）、`LibrarianPointAdmin`、`LibrarianNotificationAdmin`。每個介面都只把工作交給擁有該資料的模組，例如 `PenaltyService.adjustManually(studentId, delta, reason)`。
  - 稽核改用 `AuditLogger` 介面加上包裝函式 `audited(actionType, fn)`，和業務寫入放在同一個交易裡。
  - `selectLibrarianIdentity` 搬到 `IdentityService`。
- **Unit test**：`adjustPoints_failure_writesNoAuditLog_success_writesOne`
  1. 讓 stub 版的 `PenaltyService.adjustManually` 丟出 `PointsBelowZeroError`，再呼叫 `LibrarianPointAdmin.adjust('S1', -3, '誤記')`。
  2. 把 stub 改成成功，再呼叫一次。
  3. **預期**：
     - 第一次錯誤會往外丟，AuditLog 有 0 筆。
     - 第二次之後 AuditLog 有 1 筆，`actionType = 'POINTS'`，details 包含調整前後的點數。

## 10. Flask 原型：身分模型和規格不符、DB 路徑寫了兩次、路由裡直接寫 SQL

- **Element**：`agile/app/app.py`（`home`、`dashboard`、`admin_page`）、`agile/app/database.py`（`init_db`）。
- **Principle**：資訊隱藏、SRP、耦合。
- **Why it matters**：
  - **身分模型不符**：規格是學生輸入學號、不用密碼，館員共用一個身分。原型卻用帳號加密碼，角色叫 `admin`，和正式版的「館員」對不起來。日後移植時，很容易兩套做法都留下來。
  - **DB 路徑不一致**：`app.py` 用 `Path(__file__)` 定位資料庫，`database.py` 卻用相對於目前工作目錄的 `"agile/app/booking.db"`。所以 `init_db` 只有在 repo 根目錄執行才正常。在 `agile/app/` 裡執行 `python database.py` 會出現 `unable to open database file` 錯誤。
  - **路由做太多事**：路由同時開連線、寫 SQL、驗密碼、管 session。登入檢查和角色檢查重複寫了好幾次。連線沒有用 `with`，發生例外時不會關閉。
- **Concrete change**：
  - 在 `config.py` 定義唯一的 `DB_PATH`（可以用環境變數覆寫），app 和 `init_db` 都從這裡 import。
  - 新增 `UserRepository.find_by_student_id()`、`IdentityService.select_student()` 和 `select_librarian()`，依規格不用密碼。路由只處理 HTTP。
  - 用 `@require_role(Role.LIBRARIAN)` decorator 取代重複的檢查。
  - 或者明確把原型定位為「只驗證 UI」，以 Next.js 版為準，避免兩邊各自發展。
- **Unit test**：`test_init_db_and_app_share_db_path_regardless_of_cwd`
  1. 用 pytest 的 `monkeypatch.setenv("DB_PATH", tmp_path / "t.db")` 設定資料庫路徑，再用 `monkeypatch.chdir(tmp_path / "other")` 切到另一個目錄。
  2. 呼叫 `init_db()`，再用 Flask 的 `test_client` 以學號 `student01` 選擇身分。
  3. **預期**：沒有丟出例外；回應是 302，導向 `/dashboard`；只有 `t.db` 這個資料庫檔案存在。

  另外加一個測試 `test_admin_requires_librarian_role`：用學生身分 GET `/admin`，應回傳 403。

---

## 總結

| 編號 | Element | Principle | 一句話建議 |
|---|---|---|---|
| 1 | BookingService | SRP、DIP、耦合 | 改成送出 domain event，由各模組的 handler 處理，順便解開和 WaitlistService 的循環 |
| 2 | 可預約檢查（5 處） | 內聚、SRP | 集中到 `AvailabilityPolicy`，加上 `TimeSlot` 和 DB exclusion constraint |
| 3 | 被動逾期（6 個方法） | 內聚、資訊隱藏 | 用單一、可重複執行的 `StateReconciler`，由 API middleware 統一呼叫 |
| 4 | 共用 Prisma Client、Student.currentPoints | 資訊隱藏、共用耦合 | 每個模組管自己的 Repository，跨模組只透過窄的 Query/Command 介面 |
| 5 | 時間規則、RoomOpenSchedule | DIP | 注入 `Clock`，開放時間固定用 Asia/Taipei 計算 |
| 6 | 所有實體、字串狀態 | 資訊隱藏、內聚 | 欄位改 private，用狀態機和 enum，把集合操作搬回 service |
| 7 | NotificationRecord／Sender | DIP、OCP、SRP、LSP | 定義 `MailTransport` 契約，去重交給 DB unique 限制 |
| 8 | VirtualDevice | 耦合、DIP | 設備只提供 `setPower`，權限檢查放回 BookingService |
| 9 | LibrarianService | ISP、SRP | 拆成四個館員介面，只委派給擁有資料的模組，稽核用包裝函式處理 |
| 10 | Flask app.py／database.py | 資訊隱藏、SRP | DB 路徑只定義一次，身分模型對齊規格，角色檢查改用 decorator |

第 5 項的時區問題，我是假設伺服器跑在 Vercel 預設的 UTC。如果你們已經統一處理過時區，可以把這項的嚴重度降低。

要不要我把這份審查整理成可以分享給組員的文件？