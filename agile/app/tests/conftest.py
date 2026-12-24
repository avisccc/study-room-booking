import os
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)

# 防止測試誤連正式資料庫或使用正式部署環境
if os.getenv("DATABASE_URL") or os.getenv("VERCEL"):
    raise pytest.UsageError(
        "Unsafe test environment: unset DATABASE_URL and VERCEL. "
        "Use TEST_DATABASE_URL for an isolated PostgreSQL test database."
    )