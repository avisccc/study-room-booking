# NFR-08 平行操作一致性測試輸出

| 項目 | 內容 |
|---|---|
| 執行日期 | 2026-12-25 15:29:41 +0800 |
| commit | `57b6707c7e10856a5f2135cc37f29836cc42b907` |
| 資料庫 | PostgreSQL 17.12 on x86_64-windows, compiled by msvc-19.44.35230, 64-bit（本機免安裝版，僅綁定 127.0.0.1，測後刪除） |
| 環境 | Python 3.12.10、pytest 9.2.0、pytest-xdist 3.9.0、SQLAlchemy 2.1.10、psycopg 3.3.11、Flask 3.1.3 |
| 結束代碼 | 0 |

## 執行指令

在 `waterfall/app/` 執行。資料庫位址只由環境變數 `WATERFALL_TEST_POSTGRES_URL` 提供，不記錄其值。

```text
python -m pytest tests -v -n 5 --no-header --color=no -p no:cacheprovider -k "test_booking_concurrency or test_lock_concurrency or bk06"
```

## 與 NFR-08 直接相關的測試

- `test_bk06_five_students_compete_for_the_same_slot`：五人同時搶同房同時段，共 3 個時段。每個時段只有一筆成立，其餘四人收到 409 與「占用」說明，且沒有多餘的預約或通知。
- `test_two_requests_compete_for_one_remaining_booking`：兩個請求競爭同一剩餘名額。
- `test_lock_concurrency.py`：點數、房間、通知等其他並發情境，每種重複 20 次。

## 完整輸出

```text
============================= test session starts =============================

tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-activate-unchanged] 
tests/test_booking_concurrency.py::test_concurrent_waitlist_requests_only_one_wins[join] 
tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[early-activate-denied] 
tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u6bcf\u65e5\u6709\u6548\u9810\u7d04\u4e0d\u5f97\u8d85\u904e 8 \u5c0f\u6642] 
tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[expiry-activate-denied] 
[gw4] [  2%] PASSED tests/test_booking_concurrency.py::test_concurrent_waitlist_requests_only_one_wins[join] 
[gw0] [  5%] PASSED tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-activate-unchanged] 
[gw3] [  7%] PASSED tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u6bcf\u65e5\u6709\u6548\u9810\u7d04\u4e0d\u5f97\u8d85\u904e 8 \u5c0f\u6642] 
[gw1] [ 10%] PASSED tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[early-activate-denied] 
[gw2] [ 13%] PASSED tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[expiry-activate-denied] 
tests/test_booking_concurrency.py::test_concurrent_waitlist_requests_only_one_wins[cancel] 
tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-early-closed] 
tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-expiry-closed] 
tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u6709\u6548\u9810\u7d04\u4e0d\u5f97\u8d85\u904e 10 \u7b46] 
tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u623f\u9593\u6642\u6bb5\u5df2\u88ab\u5360\u7528] 
[gw4] [ 15%] PASSED tests/test_booking_concurrency.py::test_concurrent_waitlist_requests_only_one_wins[cancel] 
[gw0] [ 18%] PASSED tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-early-closed] 
[gw3] [ 21%] PASSED tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u6709\u6548\u9810\u7d04\u4e0d\u5f97\u8d85\u904e 10 \u7b46] 
[gw1] [ 23%] PASSED tests/test_booking_concurrency.py::test_device_operations_lock_booking_before_devices[activate-expiry-closed] 
[gw2] [ 26%] PASSED tests/test_booking_concurrency.py::test_two_requests_compete_for_one_remaining_booking[\u623f\u9593\u6642\u6bb5\u5df2\u88ab\u5360\u7528] 
tests/test_booking_concurrency.py::test_last_two_invitees_reply_concurrently_once[False] 
tests/test_booking_concurrency.py::test_last_two_invitees_reply_concurrently_once[True] 
tests/test_lock_concurrency.py::test_points_and_suspension[add_starts_one_suspension] 
tests/test_lock_concurrency.py::test_points_and_suspension[add_reaches_threshold] 
tests/test_lock_concurrency.py::test_points_and_suspension[two_no_shows] 
[gw4] [ 28%] PASSED tests/test_booking_concurrency.py::test_last_two_invitees_reply_concurrently_once[False] 
[gw0] [ 31%] PASSED tests/test_booking_concurrency.py::test_last_two_invitees_reply_concurrently_once[True] 
tests/test_lock_concurrency.py::test_points_and_suspension[expired_suspension_viewed] 
tests/test_lock_concurrency.py::test_points_and_suspension[extend_earlier_deadline] 
[gw3] [ 34%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[add_starts_one_suspension] 
[gw1] [ 36%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[add_reaches_threshold] 
tests/test_lock_concurrency.py::test_points_and_suspension[add_and_deduct] 
tests/test_lock_concurrency.py::test_points_and_suspension[keep_later_deadline] 
[gw2] [ 39%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[two_no_shows] 
tests/test_lock_concurrency.py::test_points_and_suspension[deduct_below_threshold] 
[gw4] [ 42%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[expired_suspension_viewed] 
[gw0] [ 44%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[extend_earlier_deadline] 
tests/test_lock_concurrency.py::test_points_and_suspension[decay_and_deduct] 
tests/test_lock_concurrency.py::test_points_and_suspension[deduct_last_point] 
[gw3] [ 47%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[keep_later_deadline] 
[gw1] [ 50%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[add_and_deduct] 
tests/test_lock_concurrency.py::test_pen01_recovery_uses_state_read_after_lock[deduct] 
tests/test_lock_concurrency.py::test_pen01_recovery_uses_state_read_after_lock[view] 
[gw2] [ 52%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[deduct_below_threshold] 
[gw4] [ 55%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[decay_and_deduct] 
[gw0] [ 57%] PASSED tests/test_lock_concurrency.py::test_points_and_suspension[deduct_last_point] 
tests/test_lock_concurrency.py::test_reconcile[same_overdue_booking] 
tests/test_lock_concurrency.py::test_reconcile[same_reminder] 
tests/test_lock_concurrency.py::test_reconcile[same_finished_booking] 
[gw2] [ 60%] PASSED tests/test_lock_concurrency.py::test_reconcile[same_overdue_booking] 
[gw4] [ 63%] PASSED tests/test_lock_concurrency.py::test_reconcile[same_finished_booking] 
[gw0] [ 65%] PASSED tests/test_lock_concurrency.py::test_reconcile[same_reminder] 
tests/test_lock_concurrency.py::test_batches_in_opposite_order_do_not_deadlock 
tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[schedule] 
tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[deactivate] 
[gw2] [ 68%] PASSED tests/test_lock_concurrency.py::test_batches_in_opposite_order_do_not_deadlock 
[gw4] [ 71%] PASSED tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[schedule] 
[gw0] [ 73%] PASSED tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[deactivate] 
tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[capacity] 
tests/test_lock_concurrency.py::test_students_inviting_each_other_do_not_deadlock 
tests/test_lock_concurrency.py::test_reconcile_before_booking_and_waitlist_promotion 
[gw4] [ 76%] PASSED tests/test_lock_concurrency.py::test_students_inviting_each_other_do_not_deadlock 
[gw2] [ 78%] PASSED tests/test_lock_concurrency.py::test_room_change_never_breaks_a_new_booking[capacity] 
tests/test_plan_bookings.py::test_bk06_five_students_compete_for_the_same_slot 
tests/test_lock_concurrency.py::test_overlapping_scopes_do_not_deadlock 
[gw4] [ 81%] PASSED tests/test_plan_bookings.py::test_bk06_five_students_compete_for_the_same_slot 
[gw0] [ 84%] PASSED tests/test_lock_concurrency.py::test_reconcile_before_booking_and_waitlist_promotion 
[gw1] [ 86%] PASSED tests/test_lock_concurrency.py::test_pen01_recovery_uses_state_read_after_lock[view] 
[gw3] [ 89%] PASSED tests/test_lock_concurrency.py::test_pen01_recovery_uses_state_read_after_lock[deduct] 
tests/test_plan_bookings.py::test_bk06_adjacent_slots_submitted_together_both_succeed 
tests/test_lock_concurrency.py::test_same_notice_is_sent_once[FAILED-NOTIFICATION_RETRY] 
tests/test_lock_concurrency.py::test_same_notice_is_sent_once[PENDING-NOTIFICATION_SEND] 
[gw0] [ 92%] PASSED tests/test_plan_bookings.py::test_bk06_adjacent_slots_submitted_together_both_succeed 
[gw1] [ 94%] PASSED tests/test_lock_concurrency.py::test_same_notice_is_sent_once[FAILED-NOTIFICATION_RETRY] 
[gw3] [ 97%] PASSED tests/test_lock_concurrency.py::test_same_notice_is_sent_once[PENDING-NOTIFICATION_SEND] 
[gw2] [100%] PASSED tests/test_lock_concurrency.py::test_overlapping_scopes_do_not_deadlock 

======================== 38 passed in 65.94s (0:01:05) ========================
```
