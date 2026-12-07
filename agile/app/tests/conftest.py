import sys
from pathlib import Path

# 讓測試可以 import agile/app 底下的 app.py、database.py、config.py
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
