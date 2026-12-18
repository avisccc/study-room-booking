# 討論室預約系統 — 軟體設計規格書（SDS）舊版草稿

> **歷史文件，停止維護。** 本草稿保留 HW5 當時的 Next.js／Prisma 與無密碼身分選擇設計，不代表現行實作基準。現行 SDS 請見 [`SDS.md`](./SDS.md) v1.1；HW5 正式成果仍以 `HW5_SDS.docx`／`HW5_SDS.pdf` 為準。

> 草稿，章節編號對齊老師的模板（software-design-specification-template-2024）。第 7 步會搬進 Word 模板並匯出 PDF。
> Repo：https://github.com/avisccc/study-room-booking （圖檔原始碼在 `waterfall/uml/*.mmd`）

---

## 1 Introduction（簡介）

### 1.1 Document overview（文件概述）
本文件說明討論室預約系統（瀑布組版本）的軟體設計，包括系統架構、各元件的設計、主要流程與設計決策。需求依據為 SRS [R1]。

系統讓學生查詢並預約討論室、發起多人邀請、登記候補；讓館員管理房間與開放時間、確認報到、調整點數、重試通知。
不包含：正式身分認證（以學號選擇身分）、真實寄信（Mock Mail）、真實硬體（虛擬設備）、背景排程。

本系統不是醫療器材軟體。模板中 IEC 62304 的軟體安全等級、風險管理、醫療相關演算法等內容：**N/A**。

### 1.2 References（參考文件）

#### 1.2.1 Project References
| # | 文件代號 | 文件名稱 |
|---|---|---|
| [R1] | waterfall/SRS.md | 討論室預約系統 SRS |
| [R2] | sources/requirements.md | 需求清單 |
| [R3] | sources/assumptions.md | 共同假設（技術與模擬環境） |
| [R4] | waterfall/traceability.md | 需求追溯表 |
| [R5] | waterfall/uml/*.mmd | UML 圖原始檔 |

#### 1.2.2 Standard and regulatory References
N/A（非醫療器材軟體，不適用 ISO 14971、IEC 62304 等標準）。

---

## 2 Software Architecture overview（系統架構總覽）

![系統架構](uml/architecture.png)

原始檔：`waterfall/uml/architecture.mmd`

### 2.1 執行環境與技術
| 項目 | 選擇 |
|---|---|
| 語言 | TypeScript |
| 框架 | Next.js（前後端同專案）＋ Tailwind CSS |
| 資料庫 | PostgreSQL（Neon 免費方案）＋ Prisma |
| 執行／部署 | Vercel Hobby（Serverless，Node.js runtime）；使用者端為一般瀏覽器（手機與電腦） |
| 通知 | Mock Mail Adapter（不真的寄信） |
| 排程 | 不使用；到期狀態在查詢或操作時被動處理（FR-48） |

### 2.2 分層
| 層 | 職責 | 不做的事 |
|---|---|---|
| 頁面（學生／館員） | 顯示資料、收集輸入 | 不含業務規則 |
| API 層（Route Handlers） | 身分檢查、輸入格式驗證、把錯誤轉成訊息 | 不直接使用 Prisma |
| 服務層 | 預約限制、衝突、候補遞補、記點與停權等業務規則 | 不知道 HTTP 細節 |
| Adapter | 寄送通知、控制虛擬設備 | 不含業務規則 |
| 資料存取層（Prisma） | 讀寫資料庫 | 不含業務規則 |

依賴方向只能由上往下。

### 2.3 元件一覽
| 元件 | 負責 | 主要類別（見類別圖） | 對應需求 |
|---|---|---|---|
| RoomService | 房間、開放時間、可用時段查詢 | StudyRoom、RoomOpenSchedule | FR-03～FR-06 |
| BookingService | 建立、修改、取消、報到、未到場、結束 | Booking、BookingStatus | FR-08～FR-20、FR-32～FR-34 |
| InvitationService | 多人邀請、接受、拒絕 | BookingInvitation | FR-21～FR-25 |
| WaitlistService | 候補申請、退出、自動遞補 | WaitlistEntry | FR-26～FR-31 |
| PenaltyService | 記點、每 7 天恢復、停權 | PenaltyPointItem、PointAdjustmentLog、SuspensionRecord | FR-37～FR-40 |
| LibrarianService | 館員操作與稽核紀錄 | LibrarianAuditLog | FR-07、SRC-49 |
| NotificationSender | 通知去重、模擬寄送、重試 | NotificationRecord | 通知相關 FR |
| DeviceController | 虛擬設備開關 | VirtualDevice | FR-47 |

---

## 2A Design decisions and rationale（設計決策與理由）

> 作業要求新增的章節，放在架構總覽之後。每個決策寫：決定什麼、背後的 Ch.5 原則、取捨。

### D1　業務規則放在服務層，資料類別只存資料

**決定：** 類別圖中 `Booking`、`StudyRoom` 等類別只表示資料（對應 Prisma model）。預約、取消、報到等規則寫在 `BookingService`、`RoomService` 等服務類別。

**原則：** 高內聚（cohesion）、關注點分離、SRP。例如取消預約時要同時檢查 3 小時期限、更新狀態、觸發候補遞補、寄通知，牽涉 4 個類別；把它寫在 `Booking` 裡，`Booking` 就得認識候補和通知，責任過多。放在服務層，`Booking` 只負責「預約的資料」，流程由服務協調。另外 `StudyRoom.createRoom()`、`searchAvailableRooms()` 這類「建立／搜尋很多間房」的動作，本來就不屬於單一房間物件。

**取捨：**
- 好處：每個服務可以單獨測試；資料類別可直接沿用 Prisma 產生的型別。
- 代價：資料類別變成「只有欄位」的貧血模型（anemic domain model），規則分散在服務中，要看服務才知道一筆預約能做什麼。
- 因此原本類別圖要更新為 v2（方法移到服務類別）。

### D2　通知與虛擬設備透過介面存取（NotificationSender、DeviceController）

**決定：** 服務層只依賴 `NotificationSender`、`DeviceController` 兩個介面；目前的實作是 `MockMailAdapter` 和 `VirtualDeviceAdapter`。

**原則：** 相依反轉（DIP）、資訊隱藏（information hiding）、低耦合。寄信和硬體是外部系統，目前只是模擬，日後可能換成真的 Email 服務或真實門禁設備。

**取捨：**
- 好處：換實作時服務層不用改；單元測試可以放入假物件（fake），檢查「有沒有送出通知」而不必真的寄。
- 代價：多一層抽象，多寫介面檔案。對只有一種實作的情況，這有違反 YAGNI 的疑慮；我們接受這個代價，因為測試馬上就需要假物件。

### D3　不用背景排程，到期狀態在操作時被動處理

**決定：** 「逾 10 分鐘未報到記為未到場」「到期自動完成」「每 7 天恢復 1 點」「候補到開始時間結案」不靠排程工作。每次相關查詢或操作前，服務先呼叫一個內部步驟處理該房間或該學生的逾期狀態（FR-48）。

**原則：** KISS／YAGNI：免費方案不適合常駐排程，也降低實作複雜度。深模組（deep module）：這個「先補處理逾期狀態」的步驟藏在服務內部，呼叫者只要呼叫 `createBooking()`、`getMyRecords()`，不用知道有這一步。

**取捨：**
- 好處：不需要排程服務、不額外消耗免費額度、行為可以用測試重現（給定「現在時間」即可）。
- 代價：沒人操作時，資料庫裡的狀態會暫時是舊的；每次請求多幾次查詢。通知也只會在有人操作時才送出，不保證準時。

### D4　違規點數逐筆記錄，以 FIFO 抵銷，對外只提供「目前點數」

**決定：** 每次未到場新增一筆 `PenaltyPointItem`，恢復或館員扣點時依時間先後（FIFO）標記抵銷。`PenaltyService` 對外只提供 `getPoints(studentId)`、`recordNoShow()`、`adjust()` 等少數方法。

**原則：** 資訊隱藏、深模組：FIFO 抵銷與停權判斷的細節不外露，其他服務不能直接改點數。

**取捨：**
- 好處：每一點的來源（哪筆預約）和抵銷時間都可追查，符合館員查核需求；規則改變時只改 `PenaltyService`。
- 代價：比單一數字欄位多存很多列，計算目前點數要彙總查詢；需要索引才不會變慢。

---

## 3 Software design specification（各元件設計）
（第 7 步再寫：每個元件依模板寫 3.x.1 設計描述、3.x.2 流程、3.x.3 介面、3.x.6 需求對應；3.x.4、3.x.5 安全設計標 N/A 或簡述。）

主要流程圖：
- 預約與多人邀請：`uml/sequence-booking.png`
- 取消與候補遞補：`uml/sequence-cancel-waitlist.png`
- 報到、未到場記點與設備：`uml/sequence-checkin-noshow.png`
- 預約狀態：`uml/state-booking.png`
- 候補狀態：`uml/state-waitlist.png`

## 4 SOUP identification（第三方套件）
（第 7 步再寫：Next.js、Prisma、Tailwind CSS 等，含版本與授權。）

## 5 Critical Requirements
N/A（SRS 未標記關鍵需求）。

## Appendix A　AI design-review log
（第 4～6 步產出）
