# US-14 / US-15 UML 循序圖

## US-14 多人預約與邀請

~~~mermaid
sequenceDiagram
    actor Owner as 預約者
    actor Member as 受邀學生
    participant Web as Flask
    participant Invite as Invitations
    participant DB as Database
    participant Mail as Mock Mail

    Owner->>Web: 發送多人邀請
    Web->>Invite: create_invitation()
    Invite->>DB: 驗證學生、時段、容量
    Invite->>DB: 建立待確認邀請
    Invite->>Mail: 發送邀請通知
    Member->>Web: 接受或拒絕邀請
    Web->>Invite: respond_invitation()

    alt 受邀者拒絕
        Invite->>DB: 取消邀請
        Invite->>Mail: 通知相關成員
    else 尚有成員未回覆
        Invite->>DB: 保持待確認
    else 全員接受
        Invite->>DB: 重新驗證成立規則
        alt 可以預約
            Invite->>DB: 建立預約與參與名單
            Invite->>Mail: 預約成立通知
        else 房間衝突且同意候補
            Invite->>DB: 建立多人候補
            Invite->>Mail: 轉候補通知
        else 不符合條件
            Invite->>DB: 取消邀請
            Invite->>Mail: 取消通知
        end
    end
~~~

## US-15 候補與自動遞補

~~~mermaid
sequenceDiagram
    actor Student as 候補學生
    actor Owner as 原預約者
    participant Web as Flask
    participant Queue as Group Booking
    participant DB as Database
    participant Mail as Mock Mail

    Student->>Web: 加入候補
    Web->>Queue: join_waitlist()
    Queue->>DB: 驗證候補資格
    Queue->>DB: 建立候補申請
    Owner->>Web: 取消原預約
    Web->>DB: 更新預約狀態
    Web->>Queue: promote_waitlist()

    loop 依候補順序檢查
        Queue->>DB: 重新驗證時段與資格
        alt 可以遞補
            Queue->>DB: 建立正式預約
            Queue->>DB: 更新為已遞補
            Queue->>Mail: 候補成功通知
        else 已逾期
            Queue->>DB: 更新為已失效
        else 暫時不符合條件
            Queue->>DB: 保留候補
        end
    end
~~~

## 設計重點

- 全員接受後才成立多人預約。
- 候補依房間與加入順序處理。
- 正式預約取消後觸發自動遞補。
- 使用資料庫交易及寫入鎖保護資料一致性。
- 保留身分驗證、操作權限及 CSRF 保護。
