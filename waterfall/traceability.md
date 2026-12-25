# 瀑布組需求追溯表 Traceability Matrix

> **維護者**：C（瀑布組 建模與建構）
> **基準版本**：已核對 `waterfall/SRS.md` v1.1（FR-01～FR-49、NFR-01～NFR-13）
> **核對狀態**：所有需求均已完成來源與 UML 映射；測試編號已依 `test-plan.md` 的 59 項補上，NFR-02、NFR-06 尚無對應測試項目；程式 PR 待後續階段補齊。


## 1 功能需求追溯

| 需求編號 | 需求摘要 | 來源 | SDS/UML 對應 | 程式(PR) | 測試編號 | 對應的敏捷 story(比較用) |
|---|---|---|---|---|---|---|
| FR-01 | 帳密登入、登出、切換帳號 | SRC-01 | SDS 5.1；`class-diagram-v3.mmd` IdentityService／UserAccount；`sequence-login.mmd` | 待實作 | AUTH-01～04 | 待補 |
| FR-02 | Session、角色、擁有者權限與資料隔離 | SRC-02 | SDS 5.1、6；`class-diagram-v3.mmd` IdentityService；`sequence-login.mmd` | 待實作 | AUTH-05～08 | 待補 |
| FR-03 | 房間、開放時間與指定時段查詢 | SRC-03 | SDS 2.3；v3 RoomService／StudyRoom／RoomOpenSchedule | 待實作 | RM-01 | 待補 |
| FR-04 | 依設備、容量、日期及時段搜尋 | SRC-04 | SDS 2.3；v3 RoomService／AvailabilityPolicy | 待實作 | RM-02 | 待補 |
| FR-05 | 新增、修改、停用房間並保護有效預約 | SRC-05 | SDS 2.3、4.3；v3 RoomService／StudyRoom | 待實作 | RM-03 | 待補 |
| FR-06 | 開放時間管理且不破壞有效預約 | SRC-06 | SDS 2.3；v3 RoomService／RoomOpenSchedule／CampusTime | 待實作 | RM-04 | 待補 |
| FR-07 | 館員依條件查詢預約 | SRC-07 | SDS 5.7～5.8；v3 LibrarianService／StateReconciler | 待實作 | RM-05 | 待補 |
| FR-08 | 單人／多人建立預約及衝突候補 | SRC-08 | SDS 5.2～5.4；`sequence-booking.mmd` | 待實作 | BK-01 | 待補 |
| FR-09 | 已驗證學生查詢自己的各類紀錄 | SRC-09 | SDS 5.1、6；v3 IdentityService／Booking／Invitation／Waitlist | 待實作 | AUTH-07 | 待補 |
| FR-10 | 預約者修改房間與時間，排除原預約 | SRC-10 | SDS 5.2；v3 BookingService.modify／AvailabilityPolicy.excludeBookingId | 待實作 | BK-02～03 | 待補 |
| FR-11 | 預約者取消並依狀態觸發通知／遞補 | SRC-11 | SDS 5.2、5.4；`sequence-cancel-waitlist.mmd` | 待實作 | BK-04、WL-01 | 待補 |
| FR-12 | 整點且每次 1～4 小時 | SRC-12 | SDS D5、5.2；v3 TimeSlot | 待實作 | BK-08 | 待補 |
| FR-13 | 預約者每日 8 小時，參與者不計 | SRC-13 | SDS D5、5.2；v3 AvailabilityPolicy／BookingParticipant | 待實作 | BK-05、BK-03 | 待補 |
| FR-14 | 預約者最多 10 筆有效預約 | SRC-14 | SDS D5、5.2；v3 AvailabilityPolicy | 待實作 | BK-05、BK-03 | 待補 |
| FR-15 | 同房有效預約不可重疊 | SRC-15 | SDS 4.3、5.2；v3 TimeSlot／AvailabilityPolicy | 待實作 | BK-06、BK-03 | 待補 |
| FR-16 | 停權只限制預約者成立／遞補 | SRC-16 | SDS 5.2、5.5；v3 AvailabilityPolicy／PenaltyService | 待實作 | BK-05、BK-03 | 待補 |
| FR-17 | 未來、房間啟用且位於開放時間 | SRC-17 | SDS D5、5.2；v3 CampusTime／RoomOpenSchedule | 待實作 | BK-03、BK-09 | 待補 |
| FR-18 | 修改／取消期限 3 小時 | SRC-18 | SDS 5.2；`sequence-cancel-waitlist.mmd` | 待實作 | BK-02、BK-04、BK-03 | 待補 |
| FR-19 | 僅已預約／已報到占房與額度 | SRC-19 | SDS 5.2、9；`state-booking.mmd` | 待實作 | BK-07、BK-01、BK-03 | 待補 |
| FR-20 | 預約六種狀態及時間／原因 | SRC-20 | SDS 4.2；v3 Booking／BookingStatus；`state-booking.mmd` | 待實作 | BK-10 | 待補 |
| FR-21 | 依學號／Email 邀請且保存候補意向 | SRC-21 | SDS 4.2、5.3；v3 Booking.agreeToWaitlist／InvitationService／Student | 待實作 | INV-01 | 待補 |
| FR-22 | 待確認不占房與額度且到開始時逾期 | SRC-22 | SDS 5.3、5.7、9；`sequence-booking.mmd`、`state-booking.mmd` | 待實作 | BK-07、INV-02 | 待補 |
| FR-23 | 全員接受後透過 BookingCommands 共用介面成立或候補 | SRC-23 | SDS 5.2～5.3；v3 InvitationService→BookingCommands.createFromAcceptedInvitation；`sequence-booking.mmd` | 待實作 | INV-01～02 | 待補 |
| FR-24 | 任一拒絕則結束邀請並取消整筆申請 | SRC-24 | SDS 5.3；v3 BookingInvitation；`state-booking.mmd` | 待實作 | INV-03 | 待補 |
| FR-25 | 預約者加受邀者不得超過容量 | SRC-25 | SDS 5.2～5.3；v3 AvailabilityPolicy | 待實作 | INV-04 | 待補 |
| FR-26 | 與有效預約衝突時可候補 | SRC-26 | SDS 5.4；v3 WaitlistService／WaitlistEntry | 待實作 | WL-03 | 待補 |
| FR-27 | 多人全員接受後才能轉候補 | SRC-27 | SDS 5.3～5.4；`sequence-booking.mmd` | 待實作 | INV-01 | 待補 |
| FR-28 | 每房共用候補，依 joinedAt 排序 | SRC-28 | SDS 4.2、5.4；v3 WaitlistEntry.joinedAt | 待實作 | WL-01 | 待補 |
| FR-29 | 候補預約者可退出並保留歷史 | SRC-29 | SDS 5.4；v3 WaitlistService.withdraw；`state-waitlist.mmd` | 待實作 | WL-04 | 待補 |
| FR-30 | 正式取消後逐筆檢查同房全部候補 | SRC-30 | SDS 5.4；v3 promoteForRoom；`sequence-cancel-waitlist.mmd` | 待實作 | WL-01 | 待補 |
| FR-31 | 跳過暫時失敗，過期／退出／成功結案 | SRC-31 | SDS 5.4；v3 lastSkipReason／statusChangedAt；`state-waitlist.mmd` | 待實作 | WL-02 | 待補 |
| FR-32 | 館員於開始至 +10 分鐘報到 | SRC-32 | SDS 5.8；`sequence-checkin-noshow.mmd` | 待實作 | CI-01 | 待補 |
| FR-33 | 超過 +10 分鐘未報到且只處理一次 | SRC-33 | SDS D3、5.7；v3 StateReconciler；`sequence-checkin-noshow.mmd` | 待實作 | REC-01 | 待補 |
| FR-34 | 到期或館員提前結束並關設備 | SRC-34 | SDS 5.7～5.8；v3 BookingService／DeviceGateway | 待實作 | REC-03、CI-02 | 待補 |
| FR-35 | 學生查詢點數與停權 | SRC-35 | SDS D4、5.5；v3 PenaltyService | 待實作 | PEN-05 | 待補 |
| FR-36 | 館員整數調整、原因與 FIFO | SRC-36 | SDS D4、5.5；v3 LibrarianService→PenaltyService | 待實作 | PEN-06 | 待補 |
| FR-37 | 未到場只對預約者記一點 | SRC-37 | SDS 5.5；v3 PenaltyPointItem.sourceBookingId；`sequence-checkin-noshow.mmd` | 待實作 | REC-01 | 待補 |
| FR-38 | 只有新增點數達 3 點才啟動 7 天停權 | SRC-38 | SDS 5.5；v3 PenaltyService.addPoint／SuspensionRecord | 待實作 | PEN-02 | 待補 |
| FR-39 | 停權延長、手動提前解禁、自然到期及自動恢復差異 | SRC-39 | SDS 4.2、5.5；v3 SuspensionRecord.endReason | 待實作 | PEN-03～04 | 待補 |
| FR-40 | 每 7 天 FIFO 恢復、重設基準並可補算多週期 | SRC-40 | SDS D4、4.2、5.5；v3 PointRecoveryState.lastAutoRecoveryAt | 待實作 | PEN-01、PEN-04 | 待補 |
| FR-41 | 指定事件與收件者通知 | SRC-41 | SDS 5.6；v3 NotificationService／NotificationRecord | 待實作 | NOT-02 | 待補 |
| FR-42 | 開始／結束提醒只給預約者 | SRC-42 | SDS 5.6～5.7；v3 StateReconciler→NotificationService | 待實作 | REC-02、NOT-03 | 待補 |
| FR-43 | Mock 寄送、失敗與原紀錄重試 | SRC-43 | SDS D2、5.6；v3 MailTransport／MockMailTransport | 待實作 | NOT-04 | 待補 |
| FR-44 | 事件＋類型＋收件者去重 | SRC-44 | SDS 4.2、5.6；v3 NotificationRecord 三欄唯一 | 待實作 | NOT-01 | 待補 |
| FR-45 | 獨立可觀察虛擬設備介面 | SRC-45 | SDS D2、5.8；v3 DeviceGateway／VirtualDeviceGateway | 待實作 | DEV-01 | 待補 |
| FR-46 | 僅已報到預約者在有效期間啟用 | SRC-46 | SDS 5.8；v3 BookingService.activateDevices；`sequence-checkin-noshow.mmd` | 待實作 | DEV-02 | 待補 |
| FR-47 | 完成／未到場關閉設備且防重 | SRC-47 | SDS 5.7～5.8；v3 StateReconciler／DeviceGateway | 待實作 | REC-03、DEV-03 | 待補 |
| FR-48 | 關聯範圍補算且可重複執行，包含待確認逾期 | SRC-48 | SDS D3、5.7；v3 StateReconciler；三份業務循序圖 | 待實作 | INV-02、REC-01～03 | 待補 |
| FR-49 | 共用館員帳號成功操作稽核 | SRC-49 | SDS 4.2、5.8；v3 LibrarianAuditLog | 待實作 | AUTH-08 | 待補 |

## 2 非功能需求追溯

| 需求 | 摘要 | 來源 | SDS／UML 對應 | 程式 PR | 測試 | 敏捷 Story |
|---|---|---|---|---|---|---|
| NFR-01 | 帳密雜湊、Session、CSRF、角色／擁有者及秘密管理 | SRC-01、02、assumptions | SDS 5.1、6；`sequence-login.mmd` | 待實作 | AUTH-01～10 | 待補 |
| NFR-02 | 重要業務資料保存於獨立 PostgreSQL | SRC-05、51、assumptions | SDS 4、7；v3 持久化實體 | 待實作 | 待補 | 待補 |
| NFR-03 | 50 名學生、10 間房、累積 1,000 筆預約 | SRC-53、assumptions | SDS 4.3、7 | 待實作 | NFR-03 | 待補 |
| NFR-04 | 手機與電腦瀏覽器完成主要流程 | SRC-50 | SDS 2.1；`architecture.mmd` Client | 待實作 | NFR-04 | 待補 |
| NFR-05 | 登入及介面操作可理解且控制項可用 | SRC-50、56 | SDS 5.1、6；`sequence-login.mmd` 與業務循序圖 | 待實作 | AUTH-01～04、NFR-05 | 待補 |
| NFR-06 | 核心交易無半筆；Mail 失敗不回退 | SRC-43、52 | SDS 4.3、D2 | 待實作 | 待補 | 待補 |
| NFR-07 | 100 筆操作中非預期錯誤不超過 1 筆 | SRC-53、54 | SDS 7、9 | 待實作 | NFR-07 | 待補 |
| NFR-08 | 同房同時段平行競爭最多一筆成功 | SRC-15、52 | SDS 4.3；v3 AvailabilityPolicy | 待實作 | NFR-08、BK-06 | 待補 |
| NFR-09 | 查詢 P95 ≤5 秒、核心寫入 P95 ≤8 秒 | SRC-53、55 | SDS 4.3、7 | 待實作 | NFR-09 | 待補 |
| NFR-10 | Python／Flask 可部署至獨立 Vercel，連獨立 Neon | assumptions | SDS 2.1、7；`architecture.mmd` | 待實作 | NFR-10 | 待補 |
| NFR-11 | 測試前記錄驗收時限，再量測兩項核心任務 | SRC-52、56 | SDS 9；業務循序圖 | 待實作 | NFR-11 | 待補 |
| NFR-12 | 共用館員帳號操作可追查但不宣稱個人歸屬 | SRC-49、FR-49 | SDS 4.2、5.8；v3 LibrarianAuditLog | 待實作 | AUTH-08 | 待補 |
| NFR-13 | 重複觸發不重複記點、轉換或通知 | SRC-44、48、FR-48 | SDS D3、5.6～5.7；v3 StateReconciler／NotificationRecord | 待實作 | NOT-01、REC-01～03 | 待補 |
