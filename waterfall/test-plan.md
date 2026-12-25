# 瀑布組測試計畫 v1.1 草稿

> B 為測試計畫主責，A 協助，C 核准。本次只先對齊登入變更及受影響的主要預約規則，實際結果與通過欄位須在系統建置後由執行者填寫。

## 1 測試前提

- 使用瀑布組獨立的 Flask 應用程式、PostgreSQL（Neon）及 Vercel 環境。
- 測試帳號、密碼與 Session／資料庫秘密由測試環境安全提供，不寫入本文件或 repo。
- 邊界時間以注入的 `Clock` 或可控制測試時間驗證，業務日界採 Asia/Taipei。
- NFR-11 的完成時限必須在邀請測試者前另行記錄，本版不自行填入固定分鐘數。

## 2 登入、授權與安全

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| AUTH-01 | FR-01、NFR-01 | 以預先建檔的學生學號及正確密碼登入。 | 建立新 Session，進入學生功能；Session 對應正確 studentId。 | 自動測試：test_auth_service.py::test_student_login_logout_and_expiry，通過<br>自動測試：test_auth_routes.py::test_student_login_redirect_prefers_student_rooms_when_registered，通過<br>自動測試：test_plan_auth.py::test_auth01_student_login_reaches_own_functions，通過 | 通過 |
| AUTH-02 | FR-01、NFR-01 | 以共用館員帳號及正確密碼登入。 | 建立新 Session，進入館員功能；不宣稱可識別個別館員。 | 自動測試：test_auth_service.py::test_role_and_owner_guards，通過<br>自動測試：test_plan_auth.py::test_auth02_librarian_enters_management_with_shared_account，通過 | 通過 |
| AUTH-03 | FR-01、NFR-01、NFR-05 | 分別輸入不存在帳號及錯誤密碼。 | 都顯示一致且可理解的失敗訊息，不建立已驗證 Session，不洩漏帳號是否存在。 | 自動測試：test_auth_service.py::test_invalid_credentials_uniform_message_and_no_session，通過<br>自動測試：test_plan_auth.py::test_auth03_failure_page_never_reveals_whether_account_exists，通過 | 通過 |
| AUTH-04 | FR-01、NFR-05 | 登入後保留原 Session Cookie 的副本，登出後以該副本再次請求受保護頁面，再以另一帳號登入。 | 服務端拒絕原 Session Cookie 的請求並要求重新登入。新帳號取得自己的角色與資料。 | 自動測試：test_student_points.py::test_student_navigation_and_revoked_session，通過<br>自動測試：test_plan_auth.py::test_auth04_old_cookie_rejected_then_other_account_gets_own_data，通過 | 通過 |
| AUTH-05 | FR-02、NFR-01 | 未登入直接請求學生及館員受保護操作。 | 服務端拒絕或導向登入，不執行業務更新。 | 自動測試：test_pr3_routes.py::test_student_isolation_and_role_guards，通過<br>自動測試：test_plan_auth.py::test_auth05_anonymous_writes_rejected_without_changes，通過<br>自動測試：test_plan_auth.py::test_auth05_anonymous_queries_rejected，通過<br>自動測試：test_plan_auth.py::test_auth05_valid_student_requests_do_work，通過 | 通過 |
| AUTH-06 | FR-02、NFR-01 | 以學生 Session 呼叫館員房間管理、報到或點數調整。 | 服務端回覆未授權，資料不變。 | 自動測試：test_bookings_routes.py::test_bookings_api_auth_csrf_and_reconcile_scope_required，通過<br>自動測試：test_plan_auth.py::test_auth06_student_cannot_run_librarian_writes，通過<br>自動測試：test_plan_auth.py::test_auth06_valid_librarian_requests_do_work，通過<br>自動測試：test_plan_auth.py::test_auth06_student_cannot_open_librarian_pages，通過 | 通過 |
| AUTH-07 | FR-02、FR-09、NFR-01 | 學生 A 以自己的 Session 查詢／修改學生 B 的預約、邀請、候補或點數。 | 服務端依擁有者拒絕；A 的「我的紀錄」不含 B 私人資料。 | 自動測試：test_student_bookings.py::test_other_students_cannot_operate_even_as_members，通過<br>自動測試：test_student_invitations.py::test_reply_requires_owner_csrf_and_valid_input，通過<br>自動測試：test_student_waitlist.py::test_owner_only_and_csrf，通過<br>自動測試：test_student_points.py::test_fifo_recovery_is_private_and_dispatched_once，通過<br>自動測試：test_plan_auth.py::test_auth07_student_cannot_read_or_change_another_students_data，通過 | 通過 |
| AUTH-08 | FR-49、NFR-12 | 共用館員帳號完成各類管理操作並查稽核。 | 每個成功操作保存時間、類型及目標；失敗操作不假記成功；紀錄只指向共用帳號。 | 自動測試：test_plan_auth.py::test_auth08_each_success_is_audited_and_failures_are_not，通過<br>自動測試：test_plan_auth.py::test_auth08_page_forms_are_audited_and_failures_are_not，通過<br>判定說明：需求未要求系統內的查看頁面，組內將「可查看」解釋為可由資料庫查詢 | 通過 |
| AUTH-09 | NFR-01 | 對登入、登出及任一狀態變更 POST 移除或竄改 CSRF token。 | 請求被拒絕，Session／業務資料不變。 | 自動測試：test_student_bookings.py::test_writes_require_csrf，通過<br>自動測試：test_plan_auth.py::test_auth09_login_and_logout_require_valid_csrf，通過<br>自動測試：test_plan_auth.py::test_auth09_state_changes_require_valid_csrf，通過 | 通過 |
| AUTH-10 | NFR-01 | 檢查資料庫帳號欄位、repo 與部署設定。 | 資料庫不含明文密碼；repo 不含正式帳密、Session 金鑰或 DB 連線字串。 | 自動測試：test_auth_routes.py::test_production_requires_secret_key，通過<br>自動測試：test_plan_auth.py::test_auth10_seed_stores_only_password_hashes，通過<br>自動測試：test_plan_auth.py::test_auth10_tracked_files_contain_no_credentials，通過<br>Git 歷史掃描（2026-12-25，本機可見的全部分支）：未發現正式密碼、金鑰或資料庫連線字串，只有測試值、範例文字與本機示範腳本的密碼<br>尚缺：Vercel 部署設定未檢查（待人工） | 待測 |

## 3 預約、邀請與候補邊界

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| BK-01 | FR-08、FR-19 | 建立無受邀者合法預約；另建立待確認與候補申請。 | 只有 BOOKED 占房與預約者額度；待確認、候補不占用。 | 自動測試：test_booking_service.py::test_pending_and_waiting_do_not_occupy_but_new_booking_does，通過<br>自動測試：test_plan_bookings.py::test_bk01_only_booked_uses_room_and_quota，通過（目前只在 SQLite 執行） | 通過 |
| BK-02 | FR-10、FR-18 | 在允許期限內把既有預約同時改到另一房間及另一時段。 | 依新內容重驗後成功，原占用釋出；參與名單不變。 | 自動測試：test_booking_service.py::test_modify_changes_room_time_preserves_members_and_releases_slot，通過<br>自動測試：test_plan_bookings.py::test_bk02_move_room_and_time_releases_original_slot，通過（目前只在 SQLite 執行） | 通過 |
| BK-03 | FR-10、FR-13～19 | 修改既有預約時，讓新內容衝突或超額；檢查額度計算排除原預約。 | 合法修改不因重算原預約而誤拒；非法修改失敗且原預約完整保留。 | 自動測試：test_booking_service.py::test_modification_replaces_hours_and_count_at_both_limits，通過<br>自動測試：test_student_bookings.py::test_failed_edit_leaves_original_intact，通過<br>自動測試：test_plan_bookings.py::test_bk03_edit_at_both_limits_excludes_original，通過（目前只在 SQLite 執行）<br>自動測試：test_plan_bookings.py::test_bk03_rejected_edit_changes_nothing，通過（目前只在 SQLite 執行） | 通過 |
| BK-04 | FR-11、FR-18 | 測試恰好 3 小時與少於 3 小時取消 BOOKED；另在距開始少於 3 小時但尚未開始，以及恰好到開始時間時取消 PENDING_CONFIRMATION。 | BOOKED 恰好 3 小時允許、少於 3 小時拒絕；PENDING_CONFIRMATION 在開始前可取消且不觸發候補，到開始時間後不得再依主動取消處理。 | 自動測試：test_student_bookings.py::test_three_hour_boundary_and_members_preserved，通過<br>自動測試：test_invitation_service.py::test_owner_cancellation_one_second_before_start_never_promotes，通過<br>自動測試：test_invitation_service.py::test_at_start_persist_expiry_instead_of_reply_or_owner_cancellation，通過 | 通過 |
| BK-05 | FR-13、FR-14、FR-16 | 讓學生作為預約者與參與者分別觸及每日 8 小時、10 筆、停權邊界。 | 額度及停權只限制預約者；參與他人預約不占自己的額度且停權者仍可作參與者。 | 自動測試：test_availability_policy.py::test_tenth_allowed_eleventh_rejected_and_conflict_is_not_the_only_issue，通過<br>自動測試：test_plan_bookings.py::test_bk05_participation_does_not_use_count_or_hours，通過<br>自動測試：test_plan_bookings.py::test_bk05_suspended_student_can_join_but_not_book，通過<br>自動測試：test_plan_bookings.py::test_bk05_tenth_booking_allowed_eleventh_rejected，通過（目前只在 SQLite 執行） | 通過 |
| BK-06 | FR-15、NFR-08 | 同時送出同房同時段請求，另測前筆結束等於後筆開始。 | 平行競爭最多一筆有效預約成功；相鄰端點可成立；無半筆資料。 | 自動測試：test_availability_policy.py::test_adjacent_slots_and_cross_room_overlap，通過<br>自動測試：test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking，通過<br>自動測試：test_plan_bookings.py::test_bk06_five_students_compete_for_the_same_slot，通過<br>自動測試：test_plan_bookings.py::test_bk06_adjacent_slots_submitted_together_both_succeed，通過<br>並發測試環境：本機 PostgreSQL 17.12（免安裝版）；另外重複執行 3 次均通過 | 通過 |
| BK-07 | FR-19、FR-22 | 在待確認／候補／BOOKED／CHECKED_IN／完成等狀態查空房與額度。 | 只有未結束的 BOOKED／CHECKED_IN 占用。 | 自動測試：test_availability_policy.py::test_only_active_statuses_occupy_room_and_quota，通過<br>自動測試：test_availability_policy.py::test_end_equal_now_releases_room_and_quota，通過<br>自動測試：test_availability_policy.py::test_waiting_and_participation_do_not_consume_personal_quota，通過<br>自動測試：test_plan_bookings.py::test_bk07_search_and_quota_for_every_status，通過（目前只在 SQLite 執行） | 通過 |
| INV-01 | FR-21、FR-23、FR-27 | 建立時分別保存同意／不同意候補；最後一人接受時模擬可預約、只有房間衝突且同意候補、房間衝突但未同意候補、其他規則失敗。 | 透過 `BookingCommands.createFromAcceptedInvitation` 使用同一組成立規則且只產生一種結果；只有已保存同意意向的純房間衝突會轉候補，候補保留預約者與全部參與者，其餘失敗取消並保留原因。 | 自動測試：test_invitation_service.py::test_only_invitee_can_reply_once_and_final_acceptance_reuses_booking，通過<br>自動測試：test_invitation_service.py::test_last_acceptance_rechecks_rules_and_persists_failed_application，通過<br>自動測試：test_invitation_service.py::test_group_waitlist_then_official_cancellation_promotes_once，通過<br>自動測試：test_plan_bookings.py::test_inv01_final_acceptance_has_exactly_one_outcome，通過（目前只在 SQLite 執行） | 通過 |
| INV-02 | FR-22、FR-23、FR-48 | 建立尚未全員回覆的待確認申請，將時間推至恰好 `startAt` 後由查看／接受邀請觸發兩次 reconcile，再嘗試接受。 | 第一次即取消申請、結束未完成邀請並建立一次通知；第二次不重複處理；過期邀請不得接受、成立或轉候補。 | 自動測試：test_student_invitations.py::test_start_time_expires_only_mine_once，通過<br>自動測試：test_plan_bookings.py::test_inv02_expiry_at_start_is_processed_once，通過（目前只在 SQLite 執行） | 通過 |
| INV-03 | FR-24 | 一名受邀者拒絕待確認邀請，之後由其他尚未回覆者嘗試接受。 | 整筆申請取消，保存拒絕者、時間與原因，結束其他邀請並通知相關人；取消後不得再接受、成立或轉候補。 | 自動測試：test_invitation_service.py::test_rejection_closes_only_unanswered_and_preserves_reason，通過 | 通過 |
| WL-01 | FR-28、FR-30 | 同房建立不同完整時段的多筆候補；取消一筆正式預約。 | 依同房全部候補的 joinedAt 逐筆檢查，不限原取消時段；每成功一筆後用最新占用檢查後續者。 | 自動測試：test_waitlist_service.py::test_fifo_all_room_entries_recheck_new_occupancy_and_retry_later，通過<br>自動測試：test_plan_bookings.py::test_wl01_wl02_queue_is_processed_in_join_order，通過（目前只在 SQLite 執行） | 通過 |
| WL-02 | FR-31 | 候補依序包含過期、停權／超額、可成功及重疊項目。 | 過期結案；暫時失敗記原因並保留；一人失敗不阻止後續；不產生雙重占用。 | 自動測試：test_waitlist_service.py::test_skip_expired_suspended_over_quota_and_partial_conflict，通過<br>自動測試：test_plan_bookings.py::test_wl01_wl02_queue_is_processed_in_join_order，通過（目前只在 SQLite 執行） | 通過 |

## 4 點數、通知與 Reconciler

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| PEN-01 | FR-40 | 建立不同時間的多筆點數與前次自動恢復時間，讓目前時間跨越數個恢復週期後觸發查詢；全部清零後再新增一點。 | 依各次應恢復時刻與 FIFO 一次補算所有到期恢復，每次間隔至少 7 天；重複查詢不再抵銷；清零後恢復基準重設，新點由其 `occurredAt` 重新起算。 | 自動測試：test_penalty_service.py::test_multi_cycle_auto_decay_and_baseline_reset，通過<br>自動測試：test_student_points.py::test_new_point_after_recovery_starts_its_own_cycle，通過<br>並發探查（2026-12-25，本機 PostgreSQL 17.12，repo 外腳本）：單人操作通過，並發失敗。兩人同時查詢並控制先後順序時，4 次有 2 次多恢復 1 點。原因：未鎖定資料列 | 待測 |
| PEN-02 | FR-38 | 分別測試新增點數使 2→3，以及停權已自然到期但仍有 3 點時只執行查詢／資格檢查。 | 2→3 的新增事件啟動 7 天停權；純查詢與資格檢查不得建立或重新啟動停權。 | 自動測試：test_penalty_service.py::test_no_show_idempotency_and_suspension_start_extend，通過<br>自動測試：test_student_points.py::test_points_match_booking_eligibility，通過<br>並發探查（2026-12-25，本機 PostgreSQL 17.12，repo 外腳本）：單人操作通過，並發失敗。同時加點或同時判定未到場，20 次有 19 次達 3 點卻未停權，或建立兩筆重疊停權。原因：未鎖定資料列 | 待測 |
| PEN-03 | FR-39 | 在有效停權期間新增一點，分別讓「本次加點時間＋7 天」早於及晚於原期限。 | 新期限取原 `endAt` 與本次加點後 7 天之較晚者，永不縮短，且不建立重疊停權。 | 自動測試：test_penalty_service.py::test_no_show_idempotency_and_suspension_start_extend，通過<br>自動測試：test_student_points.py::test_points_match_booking_eligibility，通過<br>並發探查（2026-12-25，本機 PostgreSQL 17.12，repo 外腳本）：單人操作通過，並發失敗。停權中同時加 1 點與減 1 點，20 次有 19 次剩 3 點卻未停權。原因：未鎖定資料列 | 待測 |
| PEN-04 | FR-39、FR-40 | 分別以手動減點至低於 3、自動恢復至低於 3、以及時間到達停權期限處理有效停權。 | 手動減點立即解禁並記手動原因；自動恢復不提前解禁；自然到期依期限解除並記自然原因，三種結果可區分。 | 自動測試：test_penalty_service.py::test_auto_decay_does_not_lift_suspension_early_but_manual_deduct_does，通過<br>並發探查（2026-12-25，本機 PostgreSQL 17.12，repo 外腳本）：單人操作通過，並發失敗。4 點停權中同時各減 1 點，20 次有 19 次剩 3 點且未解禁。原因：未鎖定資料列 | 待測 |
| NOT-01 | FR-44、NFR-13 | 對同一業務事件、通知類型、收件者重複觸發；另對不同收件者及不同事件觸發。 | 相同三元組只有一筆；不同收件者或事件可各有通知；失敗重試沿用原紀錄。 | 自動測試：test_notification_service.py::test_dedup_fail_without_rollback_and_retry_audit，通過<br>自動測試：test_booking_eligibility_integration.py::test_group_waitlist_lifecycle_with_three_students，通過<br>自動測試：test_plan_lifecycle.py::test_not01_same_event_once_but_new_events_notify_again，通過（目前只在 SQLite 執行）<br>自動測試：test_plan_lifecycle.py::test_rec01_rec03_not01_simultaneous_queries_process_once，通過（本機 PostgreSQL 17.12）<br>並發探查（2026-12-25，本機 PostgreSQL 17.12，repo 外腳本）：單人操作通過，並發失敗。同一筆失敗通知同時重試，20 次有 19 次寄送兩次。原因：未鎖定資料列 | 待測 |
| REC-01 | FR-33、FR-37、FR-48 | 對同一逾時未到場預約重複執行 reconcile。 | 狀態只轉一次、預約者只加 1 點、參與者不加點、通知與設備關閉不重複。 | 自動測試：test_booking_lifecycle_service.py::test_check_in_boundaries_and_no_show_idempotency，通過<br>自動測試：test_student_devices.py::test_no_show_rollback_then_retry_commits_only_target_once，通過<br>自動測試：test_plan_lifecycle.py::test_rec01_rec03_repeated_triggers_change_nothing_more，通過（目前只在 SQLite 執行）<br>自動測試：test_plan_lifecycle.py::test_rec01_rec03_not01_simultaneous_queries_process_once，通過（本機 PostgreSQL 17.12） | 通過 |
| REC-02 | FR-42、FR-48 | 分別以特定房間／時段查詢與無關頁面觸發 reconcile。 | 只處理 scope 內到期狀態及必要提醒；無關頁面不掃描全站、不發提醒。 | 自動測試：test_booking_lifecycle_service.py::test_reminders_only_triggered_by_librarian_query，通過<br>自動測試：test_booking_lifecycle_service.py::test_reconcile_waitlist_ids_and_mixed_scope，通過<br>自動測試：test_plan_bookings.py::test_rec02_unrelated_pages_never_reconcile_or_remind，通過<br>首次測試（2026-12-25）：test_plan_bookings.py::test_rec02_room_slot_search_releases_overdue_booking，失敗<br>失敗原因：以公開的 /rooms、/api/rooms 查詢特定時段時未補算逾時未到場（/student/rooms 正常）<br>重測（2026-12-25，#69 已修正）：test_plan_bookings.py::test_rec02_room_slot_search_releases_overdue_booking，通過 | 通過 |
| REC-03 | FR-34、FR-47、FR-48 | 對已到期 CHECKED_IN 預約重複 reconcile。 | 只完成一次並使設備關閉；其他房間設備不變。 | 自動測試：test_booking_lifecycle_service.py::test_auto_complete_at_end_time，通過<br>自動測試：test_student_devices.py::test_check_in_activate_repeat_and_finish，通過<br>自動測試：test_plan_lifecycle.py::test_rec01_rec03_repeated_triggers_change_nothing_more，通過（目前只在 SQLite 執行）<br>自動測試：test_plan_lifecycle.py::test_rec01_rec03_not01_simultaneous_queries_process_once，通過（本機 PostgreSQL 17.12） | 通過 |

## 5 非功能驗證待補

| 測試編號 | 需求 | 驗證方式 | 實際結果 | 通過? |
|---|---|---|---|---|
| NFR-03 | NFR-03 | 以 50 名學生、10 間房、累積 1,000 筆不同狀態預約抽查正確性。 | 自動測試：test_plan_dataset.py::test_nfr03_queries_rules_and_management_stay_correct，通過<br>以 SQLite 與本機 PostgreSQL 17.12（免安裝版）各執行一次，資料量為 50 名學生、10 間房、1,000 筆預約 | 待測 |
| NFR-04 | NFR-04 | 以實際手機與電腦瀏覽器完成登入、查房、預約、報到及館員管理。 | 待測 | 待測 |
| NFR-05 | NFR-05 | 測試者檢查登入錯誤、必要控制項及操作回饋是否可理解。 | 待測 | 待測 |
| NFR-07 | NFR-07 | 記錄 100 筆各類操作，包含網路中斷／恢復。 | 待測；非預期錯誤門檻 ≤1 筆 | 待測 |
| NFR-08 | NFR-08 | 執行同房同時段平行競爭並保存結果。 | 自動測試：test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking，通過<br>自動測試：test_plan_bookings.py::test_bk06_five_students_compete_for_the_same_slot，通過<br>並發測試環境：本機 PostgreSQL 17.12（免安裝版）；五人同時送出、共 3 個時段，每個時段只有一筆成立，其餘皆回覆「占用」且無殘留資料；另外重複執行 3 次均通過 | 待測 |
| NFR-09 | NFR-09 | 在 NFR-03 資料量下量測查詢及核心寫入 P95。 | 待測 | 待測 |
| NFR-10 | NFR-10 | 從說明重建／部署 Flask，確認連接瀑布組 Neon 且不依賴敏捷組。 | 待測 | 待測 |
| NFR-11 | NFR-11 | 測試前先記錄時限，再邀請未參與開發者完成學生預約與館員報到。 | 待測；時限待人工預先記錄 | 待測 |

## 6 補充功能測試

> 補齊追溯表中測試編號為「待補」的 21 條 FR。標示（需時間配合）者須在預約當下操作，或以可控制時間驗證。

### 6.1 房間與館員查詢

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| RM-01 | FR-03 | 先預約某房間一個時段，再以同日期、同時段及相鄰時段查詢；另停用一間無有效預約的房間後查詢。 | 該房間在已預約時段顯示不可預約、相鄰時段可預約；停用房間不得提供新預約。 | 自動測試：test_plan_bookings.py::test_rm01_booked_adjacent_and_disabled_rooms，通過 | 待測 |
| RM-02 | FR-04 | 同時指定容量、設備標籤、日期與時段搜尋。 | 結果都符合所選條件；該時段不可使用的房間不列為可預約。 | 自動測試：test_plan_bookings.py::test_rm02_combined_search_uses_every_condition，通過 | 待測 |
| RM-03 | FR-05 | 館員新增及修改房間；容量輸入 0；對有有效預約的房間嘗試停用，並把容量縮小到低於該預約總人數。 | 合法新增與修改成功；容量 0、停用及縮小容量均被拒絕，原預約不變。 | 自動測試：test_plan_bookings.py::test_rm03_create_update_and_protect_active_booking，通過 | 待測 |
| RM-04 | FR-06 | 修改無預約房間的開放時間；再把有有效預約的房間改成不涵蓋該預約的時間。 | 前者成功，查詢結果同步更新；後者被拒絕，開放時間與預約不變。 | 自動測試：test_plan_bookings.py::test_rm04_schedule_change_updates_search_and_protects_booking，通過 | 待測 |
| RM-05 | FR-07 | 館員分別依日期、討論室、時段查詢預約。 | 顯示正確的預約者、參與者與狀態；不影響範圍外的房間與日期。 | 自動測試：test_plan_bookings.py::test_rm05_filters_by_date_room_and_hours_within_scope，通過<br>首次測試（2026-12-25）：test_plan_bookings.py::test_rm05_shows_who_the_participants_are，失敗<br>失敗原因：館員頁面與 API 只提供參與者人數，看不到參與者是誰<br>重測（2026-12-25，#69 已修正）：test_plan_bookings.py::test_rm05_shows_who_the_participants_are，通過 | 通過 |

### 6.2 預約、邀請與候補

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| BK-08 | FR-12 | 分別送出 10:00–11:00、10:00–14:00、10:30–11:30、10:00–11:30、10:00–15:00（介面選不到者以 API 送出）。 | 前兩筆符合時長規則；後三筆拒絕且不建立預約。 | 自動測試：test_plan_bookings.py::test_bk08_whole_hours_and_duration，通過 | 待測 |
| BK-09 | FR-17 | 分別預約已過去的時段、開放時間外的時段、部分超出開放時間的時段，以及合法的未來時段。 | 前三者拒絕；合法時段成立。 | 自動測試：test_plan_bookings.py::test_bk09_future_and_fully_within_opening_hours，通過 | 待測 |
| BK-10 | FR-20 | 對已取消的預約再次修改及取消；對已報到的預約再次報到；查看紀錄。 | 不合法的狀態轉換均拒絕；每筆只有一種狀態，並保留變動時間與原因。 | 自動測試：test_plan_bookings.py::test_bk10_invalid_transitions_keep_status_time_and_reason，通過 | 待測 |
| INV-04 | FR-25 | 在 4 人房分別邀請 3 人與 4 人；另在邀請待確認期間由館員把容量縮小到不足，再讓全員接受。 | 邀請 3 人可送出、4 人立即拒絕；容量不足時不成立預約，並保留原因。 | 自動測試：test_plan_bookings.py::test_inv04_capacity_checked_on_invite_and_on_final_acceptance，通過 | 待測 |
| WL-03 | FR-26 | 對重疊時段、僅端點相鄰的時段及無衝突時段申請候補。 | 只有實際重疊時可加入；候補不占房間、每日時數與有效筆數。 | 自動測試：test_waitlist_service.py::test_positive_overlap_keeps_entire_slot_and_does_not_occupy，通過<br>自動測試：test_waitlist_service.py::test_join_requires_consent_valid_slot_and_active_overlap，通過<br>自動測試：test_availability_policy.py::test_waiting_and_participation_do_not_consume_personal_quota，通過 | 待測 |
| WL-04 | FR-29 | 學生退出自己的候補；另一學生嘗試退出他人的候補；之後取消原預約。 | 自己的候補變為「已退出」並保留歷史；他人操作被拒；已退出者不會被遞補。 | 自動測試：test_student_waitlist.py::test_search_preview_join_withdraw_history_and_no_promotion，通過<br>自動測試：test_student_waitlist.py::test_owner_only_and_csrf，通過 | 待測 |

### 6.3 報到、點數、通知與設備

| 測試編號 | 需求 | 步驟 | 預期結果 | 實際結果 | 通過? |
|---|---|---|---|---|---|
| CI-01 | FR-32 | （需時間配合）分別於開始前、開始後、恰好 +10 分鐘及超過 +10 分鐘辦理報到；報到後再報到一次。 | 開始起至恰好 +10 分鐘可報到並記錄時間；其餘及重複報到均拒絕。 | 自動測試：test_plan_lifecycle.py::test_ci01_check_in_window_and_only_once，通過 | 待測 |
| CI-02 | FR-34 | （需時間配合）館員提前結束一筆已報到預約；另一筆待結束時間過後由館員查詢觸發。 | 兩筆都變為「已完成」且只完成一次；設備關閉，之後不得再啟用。 | 自動測試：test_plan_lifecycle.py::test_ci02_finish_once_and_devices_stay_off，通過 | 待測 |
| PEN-05 | FR-35 | 以有點數、停權中、有到期應恢復點數的學生分別查看點數頁。 | 顯示補算後的有效點數；停權者顯示停權狀態與結束時間；只看得到自己的資料。 | 自動測試：test_student_points.py::test_points_match_booking_eligibility，通過<br>自動測試：test_student_points.py::test_fifo_recovery_is_private_and_dispatched_once，通過 | 待測 |
| PEN-06 | FR-36 | 館員對學生加 1 點、減 1 點；再嘗試不填原因、輸入小數、減去超過現有的點數。 | 加減成功並記錄前後點數、差額、時間與原因；後三者拒絕且點數不變。 | 自動測試：test_plan_lifecycle.py::test_pen06_adjust_logs_and_invalid_input_rejected，通過 | 待測 |
| NOT-02 | FR-41 | 依序完成預約成立、修改、取消、邀請、全員接受、拒絕，再查看相關學生的通知。 | 各事件的收件人與類型正確；同一次全員接受不重複發送成功通知。 | 自動測試：test_plan_lifecycle.py::test_not02_each_event_notifies_the_right_people_once，通過 | 待測 |
| NOT-03 | FR-42 | （需時間配合）在距開始 ≤30 分鐘及距結束 ≤10 分鐘時，由館員查詢相關預約，並重複查詢一次。 | 只有預約者收到提醒，每種最多一次；已開始不發開始提醒，已結束不發結束提醒。 | 自動測試：test_plan_lifecycle.py::test_not03_reminder_window_requester_only_and_once，通過 | 待測 |
| NOT-04 | FR-43 | 在非正式環境設定 `MOCK_MAIL_FORCE_FAIL=true` 後建立預約；改回 `false` 後由館員重試。 | 預約仍成立而通知為失敗；重試後變成功並沿用原紀錄；成功者不再寄送。 | 自動測試：test_plan_lifecycle.py::test_not04_mail_failure_keeps_booking_and_retry_reuses_record，通過 | 待測 |
| DEV-01 | FR-45 | （需時間配合）由主系統啟用設備後，開啟「虛擬設備」頁面。 | 該頁顯示對應房間設備的最新狀態與控制結果，其他房間不變。 | 自動測試：test_student_devices.py::test_check_in_activate_repeat_and_finish，通過 | 待測 |
| DEV-02 | FR-46 | （需時間配合）分別以已報到的預約者、同筆參與者、尚未報到及已完成的預約者要求啟用設備。 | 只有已報到的預約者在有效期間內可啟用；其餘拒絕且設備狀態不變。 | 自動測試：test_student_devices.py::test_identity_and_untrusted_fields，通過<br>自動測試：test_student_devices.py::test_invalid_activation_never_changes_devices，通過<br>自動測試：test_student_devices.py::test_check_in_activate_repeat_and_finish，通過 | 待測 |
| DEV-03 | FR-47 | （需時間配合）啟用設備後由館員提前結束；另讓一筆預約未到場；之後重複查詢。 | 對應設備處於關閉狀態，並保留原因與時間；重複查詢不產生重複關閉紀錄。 | 自動測試：test_student_devices.py::test_check_in_activate_repeat_and_finish，通過<br>自動測試：test_student_devices.py::test_no_show_rollback_then_retry_commits_only_target_once，通過<br>自動測試：test_device_service.py::test_device_toggle_and_no_duplicate_close，通過 | 待測 |
