"""List tables in the SQLite DB."""
import sqlite3
from pathlib import Path

db = Path(__file__).resolve().parent.parent / "data" / "operator_agent.db"
conn = sqlite3.connect(db)
tables = sorted(r[0] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type='table'"
))
print(f"tables ({len(tables)}):")
for t in tables:
    print(f"  {t}")
conn.close()