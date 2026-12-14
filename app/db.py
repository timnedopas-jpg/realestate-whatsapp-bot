"""Database access.

Production runs on Supabase (PostgreSQL) with the schema in db/schema.sql.
Local runs and tests use SQLite with the same tables and the same UNIQUE rules,
so the guarantees we test here are the ones the real database enforces.
"""

import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id          INTEGER PRIMARY KEY,
    title       TEXT    NOT NULL,
    city        TEXT    NOT NULL,
    price_eur   INTEGER NOT NULL CHECK (price_eur > 0)
);

CREATE TABLE IF NOT EXISTS leads (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    phone       TEXT    NOT NULL UNIQUE,
    created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- One row per incoming WhatsApp message. Meta can deliver the same webhook
-- twice, so message_id is UNIQUE: a retry cannot create a second row.
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT    NOT NULL UNIQUE,
    lead_id     INTEGER NOT NULL REFERENCES leads(id),
    body        TEXT    NOT NULL,
    received_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- A viewing slot can be booked once. Two agents (or two people) racing for
-- the last slot: the database accepts the first INSERT and rejects the second.
CREATE TABLE IF NOT EXISTS viewings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id  INTEGER NOT NULL REFERENCES listings(id),
    lead_id     INTEGER NOT NULL REFERENCES leads(id),
    slot        TEXT    NOT NULL,
    UNIQUE (listing_id, slot)
);

CREATE INDEX IF NOT EXISTS idx_viewings_lead ON viewings(lead_id);
"""

SEED = [
    (1, "Piso 3 hab. con vistas al mar", "Castro-Urdiales", 245000),
    (2, "Apartamento 2 hab. cerca de la playa de Brazomar", "Castro-Urdiales", 189000),
    (3, "Ático 2 hab. con terraza", "Laredo", 210000),
]


def db_path() -> str:
    return os.getenv("DB_PATH", str(Path(__file__).resolve().parent.parent / "bot.db"))


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path(), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO listings (id, title, city, price_eur) VALUES (?, ?, ?, ?)",
            SEED,
        )
