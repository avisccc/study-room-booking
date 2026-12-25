
# US-12 智慧設備控制循序圖

## 1. 使用者控制設備

```mermaid
sequenceDiagram
    actor Student as 學生
    participant Web as 設備控制頁面
    participant Flask as Flask 後端
    participant Devices as 設備控制模組
    participant DB as SQLite / PostgreSQL

    Student->>Web: 選擇設備並開啟或關閉
    Web->>Flask: POST 設備操作指令
    Flask->>Flask: 驗證 CSRF、登入及角色

    alt 身分合法
        Flask->>Devices: set_devices()
        Devices->>DB: 查詢預約與報到紀錄
        Devices->>DB: 結算相關到期預約

        alt 預約本人、已報到且在有效時間內
            Devices->>DB: 查詢目前設備狀態

            opt 設備狀態需要改變
                Devices->>DB: 更新 device_states
                Devices->>DB: 寫入 device_logs
            end

            Devices-->>Flask: 操作成功
            Flask-->>Web: 重新導向設備控制頁面
            Web-->>Student: 顯示設備狀態
        else 不符合操作條件
            Devices-->>Flask: 回傳錯誤
            Flask-->>Web: 顯示錯誤或拒絕存取
        end
    else 身分不合法
        Flask-->>Web: 拒絕請求或導向登入頁
    end
```

## 2. 預約結束自動關閉設備

```mermaid
sequenceDiagram
    participant Event as 預約結算事件
    participant Attendance as 出席與結算模組
    participant Devices as 設備控制模組
    participant DB as SQLite / PostgreSQL

    Event->>Attendance: 觸發預約結算
    Attendance->>DB: 查詢預約及報到資料

    alt 到期、提前結束或未到場
        Attendance->>DB: 寫入 reservation_outcomes
        Attendance->>Devices: deactivate_devices()
        Devices->>DB: 查詢該預約已啟用的設備

        loop 每個已啟用設備
            Devices->>DB: 將設備狀態設為 OFF
            Devices->>DB: 記錄關閉原因及時間
        end

        Devices-->>Attendance: 設備關閉完成
    else 尚未符合結算條件
        Attendance-->>Event: 維持目前狀態
    end
```

## 設計說明

- 支援照明、空調、門禁及電源的虛擬設備控制。
- 僅允許已報到且在預約時間內的預約者操作。
- 設備操作紀錄保存於 device_logs。
- 預約結算後關閉該筆預約所使用的設備。
- 採用事件觸發式結算，不使用背景排程。
- 支援 SQLite 與 PostgreSQL。
- 獨立監控頁面以每 10 秒更新方式顯示設備狀態。
