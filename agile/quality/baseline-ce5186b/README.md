# Agile 核心模組測試品質基準

日期：2026-12-22（Asia/Taipei）
版本：`agile/history-weekly` / `ce5186ba7df438c0361417c6fb77448ed91696d4`（PR #47）
對象：`agile/app/weekly_schedule.py`，包含預約成立、修改、取消、衝突檢查、時數限制與討論室開放管理。
該版本尚未整合 PR #49 等其他組員後續功能。本次測量在獨立 SQLite 暫存資料庫進行，未讀寫正式 Neon 資料。原始程式與既有測試未變更。

## 結果

| 項目 | 結果 |
|---|---:|
| 原始回歸測試 | 65 項，63 通過、2 跳過、0 失敗 |
| Statement coverage | 296 / 321 = 92.21% |
| Branch coverage | 106 / 126 = 84.13% |
| Coverage.py 綜合覆蓋率 | 402 / 447 = 89.93%（工具顯示 90%） |
| Mutants generated | 1,024（完整 weekly_schedule.py） |
| Killed | 787 |
| Survived | 235 |
| Timeout | 2 |
| No tests / skipped / suspicious | 0 / 0 / 0 |
| Mutation score（嚴格 killed / total） | 787 / 1,024 = 76.86% |
| mutmut 徽章計法（killed + timeout） | 789 / 1,024 = 77.05% |

兩項 PostgreSQL 專屬測試因未設定隔離測試伺服器而跳過。突變測試只在獨立複本產生變體，原始程式無變更。超時單列，未算入嚴格分數。未逐項確認等價突變，分母保留全部 1,024 項，避免任意排除。生存突變代表需調查的測試缺口或等價行為，不能直接視為 235 個產品缺陷。

## 結果解讀

- 例如 `weekly_schedule.x_reservation_error__mutmut_6` 把無效日期錯誤訊息加上 XX，測試未偵測，反映對回傳訊息的精確檢查不足。
- `weekly_schedule.x_reservation_error__mutmut_36` 將 SQL 關鍵字改成小寫仍生存，可能是等價突變，需人工確認。
- `weekly_schedule.x_reservation_error__mutmut_56` 將已覆蓋到結束時間的迴圈提前停止條件從 >= 改為 >，仍生存，應檢查是否對外部行為等價。
- 下一輪優先補驗證有業務意義的日期、時間邊界及狀態轉換，保留本次基準供比較。

## 重現步驟

工具：Python 3.12.16、Flask 3.1.3、Flask-WTF 1.3.0、coverage 7.18.0、mutmut 3.10.0、pytest 9.2.0（本次為 Linux）。以下為 Bash 指令，建議使用 Linux/WSL。在已檢出的版本建立暫存複本，避免將工具設定或突變輸出寫入正式程式目錄。

```bash
git worktree add --detach /tmp/agile-quality-repro ce5186ba7df438c0361417c6fb77448ed91696d4
# 在含本次紀錄的 Git checkout 根目錄執行：
cp agile/quality/baseline-ce5186b/mutmut-config.toml /tmp/agile-quality-repro/agile/app/pyproject.toml
cd /tmp/agile-quality-repro/agile/app
python -m venv /tmp/agile-quality-venv
source /tmp/agile-quality-venv/bin/activate
python -m pip install -r requirements.txt coverage==7.18.0 mutmut==3.10.0 pytest==9.2.0 Flask==3.1.3 Flask-WTF==1.3.0
unset DATABASE_URL TEST_DATABASE_URL VERCEL
export SECRET_KEY=testing-only
PYTHONPATH=tests python -m coverage run --branch --source=weekly_schedule -m unittest discover -s tests -v
python -m coverage report -m
python -m coverage json -o coverage.json
python -m mutmut run --max-children 6
python -m mutmut results --all true
python -m mutmut export-cicd-stats
```

## 證據檔案

- `unit-tests.txt`：完整回歸測試輸出。
- `coverage.txt` / `coverage.json`：覆蓋率報告與逐行資料。
- `mutation-summary.json`：mutmut 工具匯出統計。
- `mutation-results.txt`：全部 1,024 項變體的結果。
- `mutation-run-summary.txt`：執行結果摘要（省略逐秒進度）。
- `mutmut-config.toml`：重現設定。

## 期末報告待補

老師另外要求分開人類原創與 AI 起草測試的檔案，並比較兩者的覆蓋率與突變分數。現有測試來源尚未由實際作者逐一核對，因此此處只報告全部既有測試的合併基準，不能宣稱已完成兩組對照。AI 起草後由人類修改仍視為 AI 起草。請先依真實開發紀錄確認來源，然後分開測量。當其他 PR 合併後，應在最終版本重新執行。
