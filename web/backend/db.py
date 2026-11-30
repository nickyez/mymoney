from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("EXPENSE_DB", str(Path(__file__).resolve().parents[1] / "transactions.db")))


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    return db


@contextmanager
def transaction():
    db = connect()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _create_category_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        icon TEXT NOT NULL DEFAULT 'Shapes',
        color TEXT NOT NULL DEFAULT '#8a8f83',
        include_expense INTEGER NOT NULL DEFAULT 0 CHECK (include_expense IN (0,1)),
        include_income INTEGER NOT NULL DEFAULT 0 CHECK (include_income IN (0,1)),
        sort_order INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
        CHECK (include_expense=1 OR include_income=1)
    )""")


def _register_transaction_categories(db):
    existing = db.execute(
        "SELECT DISTINCT category FROM transactions WHERE trim(category)<>''"
    ).fetchall()
    next_order = db.execute("SELECT COALESCE(MAX(sort_order),-1)+1 n FROM categories").fetchone()["n"]
    for row in existing:
        name = row["category"].strip()
        if name:
            db.execute("""INSERT OR IGNORE INTO categories
                (name,icon,color,include_expense,include_income,sort_order,active)
                VALUES(?, 'Shapes', '#8a8f83', 1, 1, ?, 1)""", (name, next_order))
            next_order += 1


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with transaction() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('income','expense')),
            amount REAL NOT NULL CHECK (amount > 0),
            description TEXT NOT NULL,
            category TEXT NOT NULL,
            payment_method TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'manual',
            email_message_id TEXT UNIQUE,
            email_link TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(date);
        CREATE INDEX IF NOT EXISTS idx_transactions_category ON transactions(category);
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """)
        _create_category_table(db)
        defaults = [
            ("food", "Utensils", "#d18a43", 1, 0),
            ("transport", "CarFront", "#4c86a8", 1, 0),
            ("shopping", "ShoppingBag", "#a76a9b", 1, 0),
            ("bills", "ReceiptText", "#638f70", 1, 0),
            ("entertainment", "Ticket", "#c46b62", 1, 0),
            ("health", "HeartPulse", "#cf6d78", 1, 0),
            ("transfer", "ArrowLeftRight", "#77828d", 1, 1),
            ("topup", "Wallet", "#6387bb", 1, 0),
            ("salary", "BriefcaseBusiness", "#31856d", 0, 1),
            ("other", "Shapes", "#8a8f83", 1, 1),
        ]
        db.executemany("""INSERT OR IGNORE INTO categories
            (name,icon,color,include_expense,include_income,sort_order,active)
            VALUES(?,?,?,?,?,?,1)""",
            [(name, icon, color, expense, income, order) for order, (name, icon, color, expense, income) in enumerate(defaults)])
        _register_transaction_categories(db)
        db.execute("INSERT OR IGNORE INTO schema_migrations(version) VALUES(1)")


def transaction_dict(row: sqlite3.Row) -> dict:
    return dict(row)
