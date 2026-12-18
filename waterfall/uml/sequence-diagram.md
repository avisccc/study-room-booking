# 瀑布組 UML 循序圖

> 依據 `waterfall/SRS.md` v1.1 的核心流程繪製，保留原有預約、候補、報到與設備流程，並補上帳號密碼登入、角色授權、被動關聯觸發（FR-48）及通知去重（FR-44）。

---

## 1. 登入／登出循序圖

```mermaid
sequenceDiagram
    autonumber
    actor User as 學生／館員
    participant Web as Flask 登入頁面
    participant CSRF as CSRF 防護
    participant Identity as IdentityService
    participant DB as PostgreSQL
    participant Session as Session 機制

    User->>Web: GET /login
    Web-->>User: 登入表單＋CSRF token
    User->>Web: POST 帳號、密碼、CSRF token
    Web->>CSRF: 驗證 token
    alt token 無效
        CSRF-->>User: 400 拒絕
    else token 有效
        Web->>Identity: authenticate(username, password)
        Identity->>DB: 依 username 查 UserAccount
        DB-->>Identity: passwordHash、role、studentId、isActive
        Identity->>Identity: 安全雜湊比較
        alt 帳號不存在／停用／密碼錯誤
            Identity-->>Web: AuthenticationError
            Web-->>User: 帳號或密碼錯誤（不揭露原因）
        else 驗證成功
            Identity->>Session: 清除舊狀態並建立新 SessionContext
            Session-->>Web: Session cookie
            Web-->>User: 依 STUDENT／LIBRARIAN 導向首頁
        end
    end

    User->>Web: POST /logout＋CSRF token
    Web->>CSRF: 驗證 token
    Web->>Identity: endSession(currentSession)
    Identity->>Session: 撤銷／清除登入狀態
    Web-->>User: 導向登入頁
```

原始檔：[`sequence-login.mmd`](./sequence-login.mmd)

---

## 2. 預約與多人邀請／候補循序圖

```mermaid
sequenceDiagram
    autonumber
    actor Requester as 預約者
    actor Invitee as 受邀者
    participant Web as Flask 學生頁面／API
    participant Identity as IdentityService
    participant Reconciler as StateReconciler
    participant Booking as BookingService
    participant Invitation as InvitationService
    participant Policy as AvailabilityPolicy
    participant Waitlist as WaitlistService
    participant DB as PostgreSQL
    participant Notify as NotificationService

    Requester->>Web: 提交房間、時段、受邀名單、候補意向
    Web->>Identity: requireRole(session, STUDENT)
    Web->>Reconciler: reconcile(room＋slot＋requester, now)
    Reconciler->>DB: 補算相關到期狀態／點數／候補失效
    Web->>Booking: create(request, authenticatedStudentId)
    Booking->>Policy: check(room, slot, requester, participants, null)

    alt 非房間衝突規則不符
        Booking-->>Web: DomainError（原因）
    else 單人且可預約
        Booking->>DB: 交易建立 BOOKED
        Booking->>Notify: enqueue(成立事件, 預約者)
        Booking-->>Web: 預約成功
    else 單人僅房間衝突且同意候補
        Booking->>Waitlist: join(request, requester)
        Waitlist->>DB: 建立 WAITING（不占房／額度）
        Waitlist-->>Web: 已加入候補
    else 有受邀者
        Booking->>DB: 交易建立 PENDING_CONFIRMATION＋邀請＋agreeToWaitlist
        Booking->>Notify: enqueue(邀請事件, 各受邀者)
        Booking-->>Web: 待確認
    end

    Invitee->>Web: 接受自己的邀請
    Web->>Identity: requireStudentOwner(session, inviteeId)
    Web->>Reconciler: reconcile(bookingId＋invitationId, now)
    Reconciler->>DB: 鎖定並檢查申請狀態與 startAt
    alt 仍待確認且已到開始時間
        Reconciler->>DB: 交易設 CANCELLED、結束未完成邀請
        Reconciler->>Notify: enqueue(邀請逾期事件, 所有相關人)
        Reconciler-->>Web: 申請已逾期，不得接受
    else 申請已取消／結案
        Reconciler-->>Web: 狀態不允許接受
    else 仍待確認且尚未到開始時間
        Web->>Invitation: accept(invitationId, inviteeId)
        Invitation->>DB: 鎖定申請並保存 respondedAt
        alt 尚有人未回覆
            Invitation-->>Web: 等待其他受邀者
        else 全員接受
            Invitation->>Policy: 依最新資料重驗共用成立規則
            alt 全部通過
                Invitation->>Booking: createFromAcceptedInvitation(application, participants, tx)
                Booking->>DB: 交易更新為 BOOKED＋參與名單
            else 只有房間衝突且 agreeToWaitlist=true
                Invitation->>Waitlist: join(保留預約者＋參與者)
                Waitlist->>DB: 申請結案＋建立 WAITING
            else 未同意候補或其他規則不符
                Invitation->>DB: 取消申請並保存原因
            end
            Invitation->>Notify: enqueue(結果事件, 所有相關人)
        end
    end
```

原始檔：[`sequence-booking.mmd`](./sequence-booking.mmd)

---

## 3. 取消預約與候補自動遞補循序圖

```mermaid
sequenceDiagram
    autonumber
    actor Requester as 預約者
    participant Web as Flask 學生頁面／API
    participant Identity as IdentityService
    participant Booking as BookingService
    participant Waitlist as WaitlistService
    participant Policy as AvailabilityPolicy
    participant DB as PostgreSQL
    participant Notify as NotificationService

    Requester->>Web: 取消 bookingId
    Web->>Identity: requireStudentOwner(session, requesterId)
    Web->>Booking: cancel(bookingId, requesterId)

    alt 非本人或狀態不是 PENDING_CONFIRMATION／BOOKED
        Booking-->>Web: 拒絕並保留原預約
    else PENDING_CONFIRMATION 且尚未到開始時間
        Booking->>DB: 交易設 CANCELLED、結束邀請
        Booking->>Notify: 通知所有受邀者
        Booking-->>Web: 取消成功（不觸發遞補）
    else PENDING_CONFIRMATION 已到開始時間
        Booking-->>Web: 申請已逾期，不接受取消操作
    else BOOKED 且距開始少於 3 小時
        Booking-->>Web: 拒絕並保留原預約
    else BOOKED 且距開始至少 3 小時
        Booking->>DB: 交易設 CANCELLED、釋出占用
        Booking->>Waitlist: promoteForRoom(roomId, transaction)
        Waitlist->>DB: 依 joinedAt 讀取同房間全部 WAITING
        loop 同房間逐筆檢查（不限取消時段重疊者）
            alt 開始時間已到
                Waitlist->>DB: 設 EXPIRED＋statusChangedAt
                Waitlist->>Notify: enqueue(失效事件, 相關人)
            else 尚未過期
                Waitlist->>Policy: check(完整時段, 預約者, 參與者, null)
                alt 規則通過且完整時段空閒
                    Waitlist->>Booking: createFromWaitlist(entry, transaction)
                    Booking->>DB: 建立 BOOKED；候補設 PROMOTED
                    Waitlist->>Notify: enqueue(遞補成功事件, 相關人)
                else 暫時不符合
                    Waitlist->>DB: 保留 WAITING、記 lastSkipReason
                end
            end
        end
        Booking->>Notify: enqueue(取消事件, 預約者與參與者)
        Booking-->>Web: 取消及本輪遞補完成
    end
```

原始檔：[`sequence-cancel-waitlist.mmd`](./sequence-cancel-waitlist.mmd)

---

## 4. 館員報到、未到場記點與虛擬設備控制循序圖

```mermaid
sequenceDiagram
    autonumber
    actor Librarian as 館員
    actor Requester as 預約者
    participant Web as Flask 館員／學生頁面
    participant Identity as IdentityService
    participant Reconciler as StateReconciler
    participant Booking as BookingService
    participant Penalty as PenaltyService
    participant Device as DeviceGateway
    participant DB as PostgreSQL
    participant Notify as NotificationService

    Librarian->>Web: 查詢待報到／即將開始預約
    Web->>Identity: requireRole(session, LIBRARIAN)
    Web->>Reconciler: reconcile(查詢房間＋時段, now)
    Reconciler->>DB: 找出範圍內逾 +10 分鐘仍 BOOKED 者
    loop 每筆新未到場事件
        Reconciler->>Booking: markNoShow(bookingId, transaction)
        Booking->>Penalty: recordNoShow(requesterId, bookingId, transaction)
        Booking->>Device: setPower(roomId, off, NO_SHOW)
        Booking->>Notify: enqueue(記點／停權事件, 預約者)
    end
    Reconciler->>Notify: enqueue(符合門檻且尚未建立的提醒)
    Reconciler-->>Web: 最新清單

    Librarian->>Web: 確認預約者本人到場
    Web->>Identity: requireRole(session, LIBRARIAN)
    Web->>Booking: checkIn(bookingId, sharedLibrarianAccount)
    alt BOOKED 且開始至 +10 分鐘（含）
        Booking->>DB: 交易設 CHECKED_IN＋checkedInAt＋稽核
        Booking-->>Web: 報到成功
    else 狀態或時間不符
        Booking-->>Web: 拒絕報到
    end

    Requester->>Web: 請求啟用設備
    Web->>Identity: requireStudentOwner(session, requesterId)
    Web->>Booking: activateDevices(bookingId, requesterId)
    Booking->>DB: 驗證 requester、CHECKED_IN、有效期間
    alt 有權且仍在使用期間
        Booking->>Device: setPower(roomId, on, REQUESTER_ACTIVATION)
        Device-->>Web: 設備已開啟
    else 無權或狀態不符
        Booking-->>Web: 拒絕且設備不變
    end

    Librarian->>Web: 點擊提前結束
    Web->>Identity: requireRole(session, LIBRARIAN)
    Web->>Booking: endEarly(bookingId, sharedLibrarianAccount)
    alt CHECKED_IN 且尚未結束
        Booking->>DB: 交易設 COMPLETED＋稽核
        Booking->>Device: setPower(roomId, off, EARLY_END)
        Booking-->>Web: 使用結束且設備已關閉
    else 狀態不符
        Booking-->>Web: 拒絕提前結束
    end
```

原始檔：[`sequence-checkin-noshow.mmd`](./sequence-checkin-noshow.mmd)

> 本輪已在 repo 外以 Mermaid CLI 12.2.0 驗證四張現行循序圖可正常渲染；repo 內既有 PNG 仍保留為 HW5 歷史版本，不誤標成 v1.1。
