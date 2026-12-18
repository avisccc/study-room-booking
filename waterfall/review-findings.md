# 審查發現的問題

| PR / Story | 需求編號 | 問題類型 | 問題 | 處理方式 | 組內 / 跨組 |
|---|---|---|---|---|---|
| SRS v0.1 | FR-40 | 互相矛盾 | Issue #6 提及每週自動消點 1pt，但共同假設無背景排程，兩者實作邏輯衝突 | 開 Issue 請 A 補齊被動時間差折抵之具體定義 | 組內 |
| SRS v0.1 | FR-14 / Issue #5 | 缺漏 | Issue #5「同時有效預約數」誤植為提前3hr取消，缺乏具體上限數值 | 已開 Issue 請 A 確認上限為 10 筆並同步更新假設表 | 組內 |
| SRS v1.1 | FR-01、FR-02、NFR-01 | 互相矛盾 | 共同來源與 SRS v1.0 仍規定無密碼身分選擇，但既定變更要求帳號密碼驗證、Session、角色及擁有者檢查。 | 已在共同來源與 SRS v1.1 草稿改為預先建檔帳號、密碼雜湊、登入／登出、Session、CSRF 與服務端授權；待人工審查。 | 組內 |
| SDS v1.1 | 技術基準 | 互相矛盾 | HW5 SDS、架構圖及 UML v2 以 Next.js、Prisma、TypeScript 為正式執行環境，與 Python、Flask、PostgreSQL、Vercel 新基準不一致。 | 保留 HW5 原件，新增現行 `SDS.md`、Flask `architecture.mmd` 與類別圖 v3；舊草稿標示為歷史文件。 | 組內 |
| UML v2 | FR-01、FR-02 | 缺漏 | 類別圖沒有帳號、密碼雜湊、登入服務與角色模型，學生業務資料也和登入身分混在一起。 | v3 新增 `UserAccount`、`AccountRole`、`IdentityService`，並新增登入／登出循序圖。 | 組內 |
| UML v2／取消循序圖 | FR-30、FR-31 | 模糊 | `promoteFor(roomId, slot)` 容易被解讀成只檢查與取消時段重疊的候補，未清楚表達同房全部候補。 | 改為 `promoteForRoom(roomId)`，循序圖明列依同房全部 `joinedAt` 排序逐筆檢查。 | 組內 |
| UML v2 | FR-40 | 缺漏 | 逐筆點數模型未明確保存前次自動恢復時間，無法穩定驗證多週期補算。 | v3 新增 `PointRecoveryState.lastAutoRecoveryAt`，SDS 說明可用等價恢復歷程實作。 | 組內 |
| UML v2 | FR-44 | 缺漏 | `NotificationRecord` 的唯一描述只有事件與收件者，缺少通知類型，可能把同一事件的不同通知誤判重複。 | v3 與 SDS 將去重鍵定為業務事件＋通知類型＋收件者。 | 組內 |
| UML v2 | FR-48、NFR-13 | 模糊 | `StateReconciler.reconcile(scope, now, tx)` 未說明 scope、處理順序與重複執行條件。 | SDS 5.7 補充限定範圍、固定順序、條件更新／唯一鍵及不得由通知重試觸發全站補算。 | 組內 |
| Phase 1.1／取消循序圖 | FR-11、FR-18 | 互相矛盾 | 原拒絕分支把「距開始少於 3 小時」與狀態不符放在同一條件，可能把 3 小時限制誤套至待確認申請。 | 依狀態拆分條件：待確認於開始前可取消且不遞補；已預約才要求至少 3 小時並在合法取消後遞補。待人工複審。 | 組內 |
| Phase 1.1／SDS、UML v3 | FR-23 | 缺漏 | 循序圖呼叫 `createFromAcceptedInvitation`，但 `BookingCommands` 與 `BookingService` 未宣告相同介面。 | 補上共用介面與實作操作，明定 InvitationService 只能透過 BookingService 成立正式預約，不得直接繞過共用規則寫入。待人工複審。 | 組內 |
| Phase 1.1／邀請流程 | FR-21～24、FR-27、FR-48 | 缺漏 | 待確認資料未明示保存候補意向，StateReconciler 也未完整描述到達開始時間後取消申請、結束邀請及通知。 | 新增 `agreeToWaitlist`、待確認逾期交易與過期拒絕流程，並同步類別圖、循序圖、狀態圖及邊界測試。待人工複審。 | 組內 |
| Phase 1.1／點數設計 | FR-38～40 | 模糊 | SDS 未完整區分新增點數觸發停權、純查詢、停權延長、三種解除效果及清零後恢復基準。 | 補充新增事件限定、期限取較晚者、手動／自然／自動恢復差異、恢復基準重設與多週期逐次補算；同步資料欄位與測試。待人工複審。 | 組內 |
