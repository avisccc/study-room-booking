# 瀑布組 UML 類別圖（人工更改）

> 以 HW5 `class-diagram-v2.mmd` 為基礎，依據 `waterfall/SRS.md` v1.1 與 `waterfall/SDS.md` 更新登入、服務介面及資料模型。

```mermaid
classDiagram
    direction LR

    class IdentityService {
        <<Service>>
        +authenticate(username, password) AuthenticatedAccount
        +startSession(account) SessionContext
        +endSession(sessionId) void
        +requireRole(session, role) SessionContext
        +requireStudentOwner(session, studentId) void
    }
    class UserAccount {
        +id
        +username "unique"
        +passwordHash
        +role AccountRole
        +studentId "nullable"
        +isActive
    }
    class AccountRole {
        <<enumeration>>
        STUDENT
        LIBRARIAN
    }
    class Student {
        +id
        +studentNo "business identifier"
        +email "invitation identifier"
        +name
    }

    class BookingService {
        <<Service>>
        +create(request, actorId) Booking
        +modify(id, actorId, roomId, slot) Booking
        +cancel(id, actorId) void
        +createFromAcceptedInvitation(application, participantIds, tx) Booking
        +createFromWaitlist(entry, tx) Booking
        +checkIn(id, librarian) void
        +endEarly(id, librarian) void
        +activateDevices(id, actorId) void
    }
    class BookingCommands {
        <<interface>>
        +createFromAcceptedInvitation(application, participantIds, tx) Booking
        +createFromWaitlist(entry, tx) Booking
    }
    class AvailabilityPolicy {
        +check(roomId, slot, requesterId, participantIds, excludeBookingId) AvailabilityResult
    }
    class TimeSlot {
        <<value object>>
        +start DateTime
        +end DateTime
        +create(start, end)$ TimeSlot
        +overlaps(other) Boolean
    }
    class StateReconciler {
        +reconcile(scope, now, tx) void
    }
    class Clock {
        <<interface>>
        +now() DateTime
    }
    class CampusTime {
        +toTaipei(date) LocalDateTime
        +localDate(date) Date
    }
    class RoomService {
        <<Service>>
        +createRoom(data) StudyRoom
        +updateRoom(id, data) StudyRoom
        +deactivateRoom(id) void
        +searchAvailableRooms(query) List~StudyRoom~
        +updateOpenSchedule(roomId, schedule) void
    }
    class InvitationService {
        <<Service>>
        +invite(bookingId, inviteeIds) void
        +accept(invitationId, actorId) void
        +reject(invitationId, actorId, reason) void
        -finalizeWhenAllAccepted(bookingId, tx) void
    }
    class WaitlistService {
        <<Service>>
        +join(request, actorId) WaitlistEntry
        +withdraw(id, actorId) void
        +promoteForRoom(roomId, tx) List~Booking~
    }
    class PenaltyService {
        <<Service>>
        +addPoint(studentId, source, occurredAt, tx) PointSummary
        +recordNoShow(studentId, bookingId, tx) void
        +reconcileRecoveries(studentId, now, tx) PointSummary
        +adjustManually(studentId, delta, reason, tx) void
        +expireSuspension(studentId, now, tx) void
        +isSuspended(studentId, now) Boolean
    }
    class NotificationService {
        <<Service>>
        +enqueue(eventKey, type, recipientId, content, tx) void
        +dispatch(id) SendResult
        +retry(ids) void
    }
    class LibrarianService {
        <<Service>>
        +queryBookings(filter) List~Booking~
        +adjustStudentPoints(studentId, delta, reason) void
        +retryNotifications(ids) void
    }
    class MailTransport {
        <<interface>>
        +send(message) SendResult
    }
    class MockMailTransport
    class DeviceGateway {
        <<interface>>
        +setPower(roomId, on, reason) void
    }
    class VirtualDeviceGateway

    class StudyRoom {
        +id
        +name
        +capacity
        +equipmentTags
        +isActive
    }
    class RoomOpenSchedule {
        +roomId
        +dayOrDate
        +openAt
        +closeAt
    }
    class Booking {
        +id
        +roomId
        +requesterId
        +startAt
        +endAt
        +status BookingStatus
        +agreeToWaitlist Boolean
        +statusChangedAt
        +statusReason
    }
    class BookingStatus {
        <<enumeration>>
        PENDING_CONFIRMATION
        BOOKED
        CHECKED_IN
        CANCELLED
        COMPLETED
        NO_SHOW
    }
    class BookingParticipant {
        +bookingId
        +studentId
        +role
        +acceptedAt
    }
    class BookingInvitation {
        +bookingId
        +inviteeId
        +status InvitationStatus
        +respondedAt
        +responseReason
    }
    class WaitlistEntry {
        +id
        +roomId
        +requesterId
        +startAt
        +endAt
        +status WaitlistStatus
        +joinedAt
        +lastSkipReason
        +statusChangedAt
    }
    class WaitlistParticipant {
        +waitlistEntryId
        +studentId
    }
    class PenaltyPointItem {
        +studentId
        +sourceBookingId "unique when no-show"
        +occurredAt
        +offsetAt
        +offsetType
    }
    class PointRecoveryState {
        +studentId
        +lastAutoRecoveryAt
    }
    class SuspensionRecord {
        +studentId
        +startAt
        +endAt
        +reason
        +endedAt
        +endReason
    }
    class NotificationRecord {
        +businessEventKey
        +notificationType
        +recipientId
        +status
        +attemptAt
        +failureReason
    }
    class LibrarianAuditLog {
        +accountId "shared librarian account"
        +actionType
        +targetType
        +targetId
        +details
        +createdAt
    }

    IdentityService --> UserAccount
    UserAccount --> AccountRole
    UserAccount "0..1" --> "0..1" Student
    BookingService ..|> BookingCommands
    BookingService --> AvailabilityPolicy
    BookingService --> WaitlistService : cancel triggers promotion
    BookingService --> PenaltyService
    BookingService --> NotificationService
    BookingService --> DeviceGateway
    InvitationService --> BookingCommands : shared booking rules
    InvitationService --> AvailabilityPolicy
    WaitlistService --> BookingCommands : no direct Booking insert
    WaitlistService --> AvailabilityPolicy
    RoomService --> AvailabilityPolicy
    AvailabilityPolicy --> TimeSlot
    AvailabilityPolicy --> CampusTime
    AvailabilityPolicy --> PenaltyService
    StateReconciler --> BookingService
    StateReconciler --> WaitlistService
    StateReconciler --> PenaltyService
    StateReconciler --> NotificationService
    StateReconciler --> Clock
    CampusTime --> Clock
    LibrarianService --> PenaltyService
    LibrarianService --> NotificationService
    LibrarianService --> LibrarianAuditLog
    NotificationService --> MailTransport
    MockMailTransport ..|> MailTransport
    VirtualDeviceGateway ..|> DeviceGateway

    Booking --> BookingStatus
    Booking "1" --> "0..*" BookingParticipant
    Booking "1" --> "0..*" BookingInvitation
    WaitlistEntry "1" --> "0..*" WaitlistParticipant
    Student "1" --> "0..*" Booking : requester
    Student "1" --> "0..*" PenaltyPointItem
    Student "1" --> "0..1" PointRecoveryState
    Student "1" --> "0..*" SuspensionRecord
    Student "1" --> "0..*" NotificationRecord
    StudyRoom "1" --> "0..*" RoomOpenSchedule
    StudyRoom "1" --> "0..*" Booking
    StudyRoom "1" --> "0..*" WaitlistEntry
```

> Mermaid 原始檔：[`class-diagram-v3.mmd`](./class-diagram-v3.mmd)。本輪已在 repo 外以 Mermaid CLI 12.2.0 驗證 v3 可正常渲染；既有 `class-diagram.mmd`、`class-diagram-v2.mmd` 與 PNG 保留為歷史版本。
