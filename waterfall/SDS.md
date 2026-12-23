# 討論室預約系統軟體設計規格書 SDS v1.1

> 現行實作設計基準：`waterfall/SRS.md` v1.1。
> 歷史作業成果 `HW5_SDS.docx`、`HW5_SDS.pdf` 保持不變；本文件承接其 D1～D5、元件責任與 AI Design Review 結果。

## 文件修訂紀錄

| 版本 | 日期 | 內容 | 狀態 |
|---|---|---|---|
| v1.0 | 2026-12-07 | HW5 正式 SDS，採 Next.js、Prisma 與無密碼身分選擇。 | 歷史基準，見 `HW5_SDS.docx`／`.pdf` |
| v1.1 | 2026-12-18 | 對齊 Python、Flask、PostgreSQL（Neon）、Vercel及帳號密碼登入；修正已知 UML 與需求追溯差異。 | AI 草稿，經 A 人工複審 |

## 1 簡介

### 1.1 目的與範圍

本文件定義瀑布組後續程式骨架及實作採用的現行設計。系統供學生查詢與預約討論室、處理邀請及候補，供館員管理房間、開放時間、報到、點數、通知與設備模擬。設計只實作 SRS 已定義的行為，不新增註冊、密碼重設、Email 驗證、校方 SSO、真實寄信、真實硬體或背景排程。

### 1.2 參考文件

| 代號 | 文件 | 用途 |
|---|---|---|
| R1 | `waterfall/SRS.md` v1.1 | 需求權威基準 |
| R2 | `sources/requirements.md` | SRC-01～56 共同需求 |
| R3 | `sources/assumptions.md` | 技術、部署與驗證共同前提 |
| R4 | `waterfall/HW5_SDS.docx`／`.pdf` | v1.0 歷史設計基準 |
| R5 | `hw5/design-review-log.md` | D1～D5 重構與接受／否決理由 |
| R6 | `waterfall/traceability.md` | 需求、設計與測試追溯 |

## 2 架構總覽

### 2.1 執行環境與技術

| 項目 | v1.1 決策 |
|---|---|
| 語言 | Python |
| Web 框架 | Flask |
| 資料庫 | PostgreSQL（Neon），瀑布組使用獨立資料庫 |
| 部署 | Vercel，瀑布組使用獨立專案與環境設定 |
| 使用者端 | 手機及電腦瀏覽器 |
| 登入 | 預先建檔帳號、密碼雜湊、伺服器端驗證的 Session、角色與擁有者檢查 |
| 通知 | Mock Mail，不實際寄送 Email |
| 設備 | 獨立虛擬設備介面，不連接真實硬體 |
| 排程 | 不使用背景排程；`StateReconciler` 只在相關操作中補算對應範圍 |

兩組可使用不同 ORM、PostgreSQL 驅動、資料表結構、API 路徑與頁面模板。這些細節在瀑布組骨架階段決定，不能因此改變 SRS 行為。

### 2.2 分層與依賴方向

1. Flask Page／API 層：接收請求、CSRF 與格式驗證、載入登入上下文、轉換服務結果；不直接實作業務規則。
2. 應用服務層：`IdentityService`、`RoomService`、`BookingService`、`InvitationService`、`WaitlistService`、`PenaltyService`、`LibrarianService`、`NotificationService`、`StateReconciler`。
3. Policy／Value Object：`AvailabilityPolicy`、`TimeSlot`、`CampusTime`、`Clock`，集中共用規則與時間邊界。
4. Port／Adapter：`MailTransport`／`MockMailTransport`、`DeviceGateway`／`VirtualDeviceGateway`。
5. 資料存取層：透過待骨架階段確定的 Python 資料存取方式執行 PostgreSQL 查詢與交易；不得把 Prisma 或 Node.js runtime 視為現行要求。

依賴由外層指向服務與 Port；Adapter 實作 Port。服務不得依賴 Flask request 物件，資料存取層不得承擔業務決策。

### 2.3 元件責任

| 元件 | 主要責任 | 不負責 |
|---|---|---|
| `IdentityService` | 驗證帳密、建立／撤銷登入狀態、提供已驗證帳號角色及對應學生 | 註冊、重設密碼、SSO |
| `RoomService` | 房間、開放時間、可用時段查詢與管理 | 預約者額度 |
| `BookingService` | 建立、修改、依狀態與期限取消、由全員接受邀請／候補建立正式預約、報到、未到場、完成、設備啟用資格 | 直接寄送 Email、直接操作硬體 |
| `AvailabilityPolicy` | 以同一規則檢查時段、房間、容量、額度、停權及衝突 | 寫入 Booking |
| `InvitationService` | 邀請、接受、拒絕及全員接受後成立協調 | 候補排序 |
| `WaitlistService` | 加入、退出、依同房間加入順序遞補 | 直接繞過共用預約規則建立 Booking |
| `PenaltyService` | 逐筆點數、FIFO 抵銷、自動恢復及停權 | 預約狀態轉換 |
| `NotificationService` | 建立去重通知、Mock 寄送、失敗與重試 | 回退已成功核心交易 |
| `LibrarianService` | 館員查詢及管理協調、成功操作稽核 | 個別館員身分追查 |
| `StateReconciler` | 在明確 scope 中補算待確認逾期、其他到期狀態、提醒、點數及設備同步 | 全站掃描或背景排程 |

## 3 設計決策與理由

### D1 業務規則放在服務層

`Booking`、`StudyRoom` 等資料物件保存狀態；跨實體流程由服務協調。此決策保留 HW5 的高內聚與關注點分離方向，也避免資料物件直接依賴候補、通知與設備元件。代價是資料模型偏向貧血模型，因此服務介面與測試必須完整呈現合法操作。

### D2 外部系統透過 Port 存取

服務只依賴 `MailTransport` 與 `DeviceGateway`；目前 Adapter 為 `MockMailTransport` 與 `VirtualDeviceGateway`。Mock Mail 的失敗回傳 `SendResult`，不得以未處理例外破壞核心交易。設備資格由 `BookingService` 檢查，Gateway 只執行狀態變更，避免雙向依賴。

### D3 關聯事件由 StateReconciler 被動補算

不使用背景排程。每個用例先以房間、預約、學生、日期／時段等明確 scope 呼叫 `StateReconciler.reconcile(scope, now)`。同一事件以條件更新、唯一鍵或已處理欄位確保可重複執行，避免重複記點、通知與狀態轉換。

### D4 點數逐筆記錄並 FIFO 抵銷

每次未到場或館員加點建立獨立 `PenaltyPointItem`。自動恢復與手動減點依最早未抵銷項目處理；`PenaltyService` 依項目計算目前點數，避免在 `Student` 再保存另一份可漂移的 currentPoints。系統須保存 `lastAutoRecoveryAt`，或以等價且可驗證的恢復歷程計算前次自動恢復時間；全部點數抵銷後須重設恢復基準，使下一筆新記點自其發生時間重新起算。

### D5 共用預約規則集中並注入時間

`AvailabilityPolicy` 與 `TimeSlot` 是建立、修改、全員接受及候補遞補的共同規則入口。`excludeBookingId` 讓修改流程排除原預約的占用與額度。所有時間透過 `Clock` 注入並由 `CampusTime` 以 Asia/Taipei 解讀，避免 Vercel UTC 與本地日界不一致。

## 4 資料設計

### 4.1 身分與學生業務資料分離

| 實體 | 必要資料 | 設計約束 |
|---|---|---|
| `UserAccount` | id、username、passwordHash、role、studentId（學生帳號時）、isActive、createdAt、updatedAt | username 唯一，不保存明文密碼。學生的 `username` 採用學號 `Student.studentNo`，`studentId` 關聯 `Student.id`。共用館員帳號使用獨立的 username，不對應個別館員 |
| `Student` | id、studentNo、email、name | studentNo 與 email 用於業務辨識／邀請；不直接充當未驗證登入狀態 |
| `LoginSession` | sessionId、accountId、建立／到期／撤銷資訊 | 伺服器端 Session 儲存於 PostgreSQL 的 `LoginSession` 資料表。Cookie 設定依部署環境採 Secure、HttpOnly、SameSite |

### 4.2 核心業務資料

| 實體 | 必要資料與理由 |
|---|---|
| `Booking` | roomId、requesterId、startAt、endAt、status、agreeToWaitlist、statusChangedAt、statusReason、createdAt、updatedAt；待確認申請保存發起時的候補意向，並確保狀態時間與原因可追查 |
| `BookingParticipant` | bookingId、studentId、participantRole／acceptedAt；明確保存預約者以外的參與名單 |
| `BookingInvitation` | bookingId、inviteeId、status、respondedAt、responseReason；保存邀請回覆資訊 |
| `WaitlistEntry` | roomId、requesterId、完整起訖、status、joinedAt、lastSkipReason、statusChangedAt；`joinedAt` 是排序依據 |
| `WaitlistParticipant` | waitlistEntryId、studentId；多人候補遞補時保留已接受參與者 |
| `PenaltyPointItem` | studentId、sourceBookingId／adjustmentId、occurredAt、offsetAt、offsetType；來源防重 |
| `PointRecoveryState` 或等價歷程 | studentId、lastAutoRecoveryAt | 支援 FR-40 多週期補算且不重複恢復；沒有未抵銷點數時清除／重設恢復基準 |
| `SuspensionRecord` | studentId、startAt、endAt、reason、endedAt、endReason | 區分自然到期與手動減點提前解除；自動恢復不得提前結束現有停權 |
| `NotificationRecord` | businessEventKey、notificationType、recipientId、status、content、attemptAt、failureReason | `(businessEventKey, notificationType, recipientId)` 唯一 |
| `LibrarianAuditLog` | actionType、targetType、targetId、details、createdAt、accountId | accountId 指向共用館員帳號，不宣稱個人歸屬 |
| `VirtualDeviceState` | roomId、state、lastAction、reason、updatedAt | 與預約狀態同步且重複關閉不產生重複結果 |

### 4.3 PostgreSQL 一致性

- 建立、修改、全員接受成立、候補遞補、報到與記點在交易中完成；失敗不得留下半筆資料。
- 同房間有效預約的衝突須同時由服務規則與 PostgreSQL 交易／鎖定或等價資料庫約束防護；具體 SQL 設計待骨架階段確認。
- 通知唯一鍵與未到場來源唯一鍵防止平行請求產生重複結果。
- Mock Mail 寄送在核心交易提交後處理；寄送失敗更新通知狀態，不回退核心業務。

## 5 元件介面與主要流程

### 5.1 IdentityService

```text
authenticate(username, password) -> AuthenticatedAccount | AuthenticationError
startSession(account) -> SessionContext
endSession(sessionId) -> void
requireRole(session, role) -> SessionContext | AuthorizationError
requireStudentOwner(session, studentId) -> void | AuthorizationError
```

密碼比較使用安全雜湊函式，錯誤訊息不區分帳號不存在或密碼錯誤。登入成功後才在 PostgreSQL 建立 `LoginSession` 紀錄，瀏覽器以 Cookie 保存 Session 識別資訊。每次存取受保護功能時，服務端須查驗對應紀錄存在、未到期且未撤銷。登出時撤銷該筆 Session 並清除瀏覽器 Cookie。狀態變更請求驗證 CSRF token。

### 5.2 AvailabilityPolicy 與 BookingService

```text
AvailabilityPolicy.check(roomId, slot, requesterId, participantIds,
                         excludeBookingId=None) -> AvailabilityResult
BookingService.create(request) -> Booking | WaitlistEntry | DomainError
BookingService.modify(bookingId, actorId, roomId, slot) -> Booking
BookingService.cancel(bookingId, actorId) -> void
BookingService.createFromAcceptedInvitation(application, participantIds,
                                            transaction) -> Booking
BookingService.createFromWaitlist(entry, transaction) -> Booking
```

- `modify` 支援房間與時間同時變更，檢查時排除原預約的房間占用與額度；失敗保留原紀錄。
- `cancel` 依目前狀態套用期限：待確認只要尚未到開始時間即可取消，且不觸發候補；已預約須距原開始至少 3 小時，合法取消後才觸發同房候補遞補。
- 每日時數、有效筆數與停權只套用預約者；參與者只參與容量及名單驗證。
- 待確認及候補不占房間或額度；只有未結束的已預約／已報到占用。
- `BookingCommands` 同時公開 `createFromAcceptedInvitation` 與 `createFromWaitlist`，由 `BookingService` 實作；邀請與候補服務不得直接寫入正式 Booking。

### 5.3 InvitationService

建立多人申請時，將發起時的 `agreeToWaitlist` 保存於待確認 Booking。接受邀請前先由 `StateReconciler` 檢查該申請是否已到開始時間；已逾期者在同一交易取消申請、結束所有未完成邀請並建立相關通知，之後不得再接受或成立。

全員接受時，在同一交易鎖定申請及邀請，確認申請仍為待確認、尚未到開始時間且沒有未回覆／重複回覆，再呼叫 `AvailabilityPolicy`。全部規則通過時，`InvitationService` 透過 `BookingCommands.createFromAcceptedInvitation` 交由 `BookingService` 完成正式預約及參與名單；只有房間衝突且保存的 `agreeToWaitlist` 為真時才建立多人候補。未同意候補或任何其他規則不符時，均記錄原因、取消申請並通知，不得直接修改 Booking 繞過共用成立介面。預約者與參與者角色不得混用。

### 5.4 WaitlistService

正式「已預約」取消後，`promoteForRoom(roomId)` 讀取該房所有候補中項目，依 `joinedAt` 排序逐筆檢查，不只檢查與被取消時段重疊者。每成功一筆立即形成最新占用，再繼續下一筆；暫時不符合者記錄原因並保留候補，過期者結案。服務只能透過 `BookingService.createFromWaitlist` 建立預約。

### 5.5 PenaltyService

每次未到場或館員加點都是「新增點數事件」。新增後若點數首次達 3 點以上且當下沒有有效停權，才建立 7 天停權；有效停權期間新增點數且總點數仍達 3 點時，將期限更新為既有 `endAt` 與本次加點時間加 7 天之較晚者。單純查詢、資格檢查、自動恢復或只看到既有 3 點以上，都不得建立或重新啟動停權。

館員手動減點採 FIFO；減至 3 點以下時可立即以 `endReason=MANUAL_POINT_REDUCTION` 提前結束有效停權。自然到期另記 `endReason=NATURAL_EXPIRY`。自動恢復只抵銷點數，不提前結束當下仍有效的停權；停權仍由自然期限解除。

自動恢復以「最早未抵銷記點時間＋7 天」與「前次自動恢復時間＋7 天」的較晚者計算下一時刻。若目前時間跨越多個週期，使用各次應恢復時刻逐次 FIFO 抵銷並更新 `lastAutoRecoveryAt`，直到下一時刻尚未到期或沒有點數；不得把補算當下時間直接寫成每一週期的基準。全部點數抵銷後清除／重設恢復基準，下一筆新記點從該筆 `occurredAt` 重新起算。未到場記點、停權啟動／延長與通知建立在同一核心交易中完成；重複執行不得再次記點。

### 5.6 NotificationService

去重鍵必須包含業務事件、通知類型、收件者。重試更新同一 `NotificationRecord`，不得另建一筆。開始／結束提醒只寄給預約者；邀請與候補通知依 SRS 5.6 收件人表處理。

### 5.7 StateReconciler

`reconcile(scope, now, transaction)` 只處理呼叫用例所需範圍，例如特定房間／時段、特定預約／邀請或特定學生。固定順序為：待確認申請逾期、其他到期預約狀態與設備同步、未到場記點、候補失效、點數恢復／停權自然到期、必要提醒。

待確認申請在 `now >= startAt` 且仍未全員接受時，必須以同一交易改為已取消、保存逾期原因、結束所有未完成邀請並為相關人建立通知；後續接受請求須因狀態／時間不符而拒絕。各步驟以目前狀態及唯一鍵判斷，重複執行結果相同。點數查詢可補算恢復與自然到期，但不得因既有點數重新啟動停權。通知中心的寄送／重試不觸發全站 reconcile。

### 5.8 館員與設備

館員路由先驗證共用館員角色，再由 `LibrarianService` 委派實際服務並在成功後建立稽核。只有已報到預約的預約者能請求啟用設備；`DeviceGateway` 不自行查詢 Booking，避免與 `BookingService` 雙向耦合。

## 6 安全設計

- 密碼只保存安全雜湊；正式帳密、Session 金鑰、資料庫連線字串由環境設定提供，不提交 repo。
- Flask 路由集中驗證登入與角色；服務層再次以 actorId／studentId 驗證資料擁有者，避免只依前端欄位。
- 登入、登出及所有狀態變更採 CSRF 防護；Session cookie 的安全旗標在部署骨架中明確設定。
- 登入失敗使用一致訊息；不在紀錄中保存明文密碼、Session token 或完整連線字串。
- SQL 使用參數化查詢或所選資料存取套件的安全綁定；不串接使用者輸入。

## 7 部署與設定

瀑布組程式位於 `waterfall/app/`，部署到獨立 Vercel 專案並連接獨立 Neon PostgreSQL。必要環境變數至少包含資料庫連線資訊、Session／Flask 金鑰及初始帳號建立所需的安全輸入；名稱與初始化方式待骨架階段確認。不得依賴 `agile/app/` 的程式或資料庫。

## 8 第三方套件 SOUP

| 套件／平台 | 用途 | 決策狀態 |
|---|---|---|
| Python | 執行語言 | 本地開發環境已確認為 `3.14.11`；Vercel Python runtime 版本待部署前確認 |
| Flask（`>=3.1`） | Web 框架、路由與 Session 整合 | 已選定（`requirements.txt`）；待 B 審查 |
| Flask-SQLAlchemy（`>=3.1`） | SQLAlchemy ORM 整合 | 已選定（`requirements.txt`）；待 B 審查 |
| Flask-Migrate（`>=4.0`） | Alembic 資料庫遷移管理 | 已選定（`requirements.txt`）；待 B 審查 |
| Flask-WTF（`>=1.2`） | 表單與 CSRF 防護 | 已選定（`requirements.txt`）；待 B 審查 |
| psycopg[binary]（`>=3.2`） | PostgreSQL 驅動程式 | 已選定（`requirements.txt`）；待 B 審查 |
| python-dotenv（`>=1.0`） | 本地 `.env` 環境變數載入 | 已選定（`requirements.txt`）；待 B 審查 |
| tzdata（`>=2024.1`） | Windows 環境 `ZoneInfo("Asia/Taipei")` 時區資料 | 已選定（`requirements.txt`）；待 B 審查 |
| pytest（`>=8.0`，本地 `9.2.0`） | 自動化單元／煙霧測試 | 已選定（`requirements.txt`）；待 B 審查 |
| PostgreSQL（Neon） | 持久化資料庫 | 已確認；服務版本由平台管理 |
| Vercel | 部署平台 | 已確認；Python runtime 與入口 Adapter 設定待部署階段確認 |

上表套件版本範圍對應 `waterfall/app/requirements.txt`；Vercel 入口 Adapter 與部署時實際鎖定版本待部署階段補齊並由 B 審查。

## 9 設計驗證重點

- FR-19／22：待確認與候補不占房間或額度。
- FR-30／31：正式取消後掃描同房間全部候補並依加入順序逐筆重驗。
- FR-10：修改可更換房間與時間，並排除原預約。
- FR-23：全員接受後使用共用成立規則。
- FR-11／18：待確認於開始前可取消且不遞補；已預約取消才套用 3 小時限制並觸發遞補。
- FR-21～24／27／48：保存候補意向，待確認逾期會取消、結束邀請及通知，過期邀請不得成立。
- FR-13～16：額度與停權只約束預約者，不錯套參與者。
- FR-38～40：只有新增點數啟動／延長停權，解除原因可區分，恢復基準可重設並補算多週期。
- FR-44：通知以事件＋類型＋收件者去重。
- FR-48：reconcile 範圍明確、涵蓋必要到期事件並具冪等性。

完整流程以 `waterfall/uml/` 的現行 `.mmd` 為準；PNG 若未重新渲染，不得標示為 v1.1 現行圖。
