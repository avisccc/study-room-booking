"""資料庫路徑的唯一定義處（AI 審查建議 #10）。

app.py 與 database.py 都從這裡取得資料庫位置，
不再各自寫一份路徑；可用環境變數 DB_PATH 覆寫（測試時用）。
"""
import os
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "booking.db"


def get_db_path() -> Path:
    """回傳資料庫檔案路徑：優先用環境變數 DB_PATH，否則用 app 資料夾內的 booking.db。"""
    return Path(os.environ.get("DB_PATH", DEFAULT_DB_PATH)).resolve()
