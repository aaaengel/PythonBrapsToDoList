import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from fastapi import Depends

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "data" / "tasks.db"


def apply_migrations():
    DB_PATH.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as db:
        current_version = db.execute("PRAGMA user_version").fetchone()[0]
        migrations = BASE_DIR / "migrations"
        for script in sorted(migrations.glob("*.sql")):
            if int(script.stem) > current_version:
                db.executescript(script.read_text(encoding="utf-8"))


def get_db():
    with closing(sqlite3.connect(DB_PATH, check_same_thread=False)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db


Database = Annotated[sqlite3.Connection, Depends(get_db, scope="function")]
