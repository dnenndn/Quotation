import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  salt BLOB NOT NULL, password_hash BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS suppliers(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  tax_id TEXT);
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE,
  original_name TEXT NOT NULL, ext TEXT NOT NULL, uploaded_at TEXT NOT NULL, uploaded_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quotations(id INTEGER PRIMARY KEY, supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  number TEXT NOT NULL COLLATE NOCASE, date TEXT NOT NULL, currency TEXT NOT NULL, validity_days INTEGER,
  total_ht TEXT, total_vat TEXT, total_ttc TEXT, transport_terms TEXT, payment_terms TEXT,
  document_id INTEGER UNIQUE REFERENCES documents(id), created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(supplier_id, number));
CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY, note TEXT, approved_by TEXT NOT NULL, approved_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, ref_key TEXT UNIQUE, reference TEXT, name TEXT NOT NULL,
  brand TEXT, group_id INTEGER REFERENCES groups(id));
CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY,
  quotation_id INTEGER NOT NULL REFERENCES quotations(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id), line_no INTEGER NOT NULL, reference TEXT,
  description TEXT NOT NULL, brand TEXT, quantity TEXT NOT NULL, unit TEXT NOT NULL, list_price TEXT,
  discount TEXT, unit_price TEXT NOT NULL, line_total TEXT, vat_rate TEXT, availability TEXT);
CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  ordered_on TEXT NOT NULL, quantity TEXT NOT NULL, unit_price TEXT NOT NULL, po_number TEXT, note TEXT,
  created_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watched_files(path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL,
  seen_at TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT NOT NULL, user TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL);
"""


def data_dir() -> Path:
    root = Path(os.environ.get("IBB_DATA_DIR") or Path(__file__).resolve().parent.parent / "data")
    (root / "documents").mkdir(parents=True, exist_ok=True)
    return root


def db_path() -> Path:
    return data_dir() / "ibb.db"


@contextmanager
def connect():
    """One transaction: commits on success, rolls back on any error."""
    con = sqlite3.connect(db_path(), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def init() -> None:
    with connect() as con:
        con.executescript(SCHEMA)
        # Columns added after version 0.2.
        present = {row["name"] for row in con.execute("PRAGMA table_info(documents)")}
        for name, kind in (("status", "TEXT NOT NULL DEFAULT 'review'"), ("message", "TEXT"), ("draft", "TEXT"),
                           ("ocr", "INTEGER NOT NULL DEFAULT 0"), ("auto", "INTEGER NOT NULL DEFAULT 0"),
                           ("ai", "TEXT")):
            if name not in present:
                con.execute(f"ALTER TABLE documents ADD COLUMN {name} {kind}")
        if "stamp_duty" not in {row["name"] for row in con.execute("PRAGMA table_info(quotations)")}:
            con.execute("ALTER TABLE quotations ADD COLUMN stamp_duty TEXT")


def backup(keep: int = 14) -> None:
    """Copy the database (not the documents) once per start, keeping the latest `keep`."""
    if not db_path().exists():
        return
    folder = data_dir() / "backups"
    folder.mkdir(exist_ok=True)
    source = sqlite3.connect(db_path())
    target = sqlite3.connect(folder / f"ibb-{datetime.now():%Y%m%d-%H%M%S}.db")
    with target:
        source.backup(target)
    source.close()
    target.close()
    for old in sorted(folder.glob("ibb-*.db"))[:-keep]:
        old.unlink()


def audit(con, user: str, action: str, detail: str) -> None:
    con.execute("INSERT INTO audit(at,user,action,detail) VALUES(?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), user, action, detail))
