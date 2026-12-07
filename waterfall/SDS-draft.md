# 討論室預約系統 — 軟體設計規格書（SDS）草稿

> 草稿，之後要搬進老師的 SDS 模板。
> Repo：https://github.com/avisccc/study-room-booking （圖檔在 `waterfall/uml/*.mmd`）

## 1 簡介

### 1.1 目的
本文件說明討論室預約系統（瀑布組版本）的軟體設計：系統架構、模組分工、類別設計、主要流程與設計決策。需求依據為 `waterfall/SRS.md`。

### 1.2 範圍
系統讓學生查詢並預約討論室、發起多人邀請、登記候補；讓館員管理房間與開放時間、確認報到、調整點數、重試通知。
不包含：正式身分認證（以學號選擇身分）、真實寄信（Mock Mail）、真實硬體（虛擬設備）、背景排程。

### 1.3 不適用章節
模板中的法規（IEC 62304）、風險管理與醫療安全相關章節：**N/A**，本系統非醫療器材軟體。

## 2 系統架構總覽

![系統架構](uml/architecture.png)

原始檔：`waterfall/uml/architecture.mmd`

### 2.1 技術
| 項目 | 選擇 |
|---|---|
| 語言 | TypeScript |
| 框架 | Next.js（前後端同專案）＋ Tailwind CSS |
| 資料庫 | PostgreSQL（Neon 免費方案）＋ Prisma |
| 部署 | Vercel Hobby |
| 通知 | Mock Mail Adapter（不真的寄信） |
| 排程 | 不使用；到期狀態在查詢或操作時被動處理（FR-48） |

### 2.2 分層
| 層 | 職責 | 不做的事 |
|---|---|---|
| 頁面（學生／館員） | 顯示資料、收集輸入 | 不含業務規則 |
| API 層（Route Handlers） | 身分檢查、輸入格式驗證、把錯誤轉成訊息 | 不直接寫 SQL／Prisma |
| 服務層 | 預約限制、衝突、候補遞補、記點與停權等業務規則 | 不知道 HTTP 細節 |
| Adapter | 寄送通知、控制虛擬設備 | 不含業務規則 |
| 資料存取層（Prisma） | 讀寫資料庫 | 不含業務規則 |

依賴方向只能由上往下。

### 2.3 模組
| 模組 | 負責 | 主要類別（見類別圖） | 對應需求 |
|---|---|---|---|
| RoomService | 房間、開放時間、可用時段查詢 | StudyRoom、RoomOpenSchedule | FR-03～FR-06 |
| BookingService | 建立、修改、取消、報到、未到場、結束 | Booking、BookingStatus | FR-08～FR-20、FR-32～FR-34 |
| InvitationService | 多人邀請、接受、拒絕 | BookingInvitation | FR-21～FR-25 |
| WaitlistService | 候補申請、退出、自動遞補 | WaitlistEntry | FR-26～FR-31 |
| PenaltyService | 記點、每 7 天恢復、停權 | PenaltyPointItem、PointAdjustmentLog、SuspensionRecord | FR-37～FR-40 |
| LibrarianService | 館員操作與稽核紀錄 | LibrarianAuditLog | FR-07、SRC-49 |
| NotificationSender | 通知去重、模擬寄送、重試 | NotificationRecord | 通知相關 FR |
| DeviceController | 虛擬設備開關 | VirtualDevice | FR-47 |

### 2.4 主要流程
- 預約與多人邀請：`uml/sequence-booking.png`
- 取消與候補遞補：`uml/sequence-cancel-waitlist.png`
- 報到、未到場記點與設備：`uml/sequence-checkin-noshow.png`
- 預約狀態：`uml/state-booking.png`
- 候補狀態：`uml/state-waitlist.png`

## 3 設計決策與理由
（第 3 步再寫）
