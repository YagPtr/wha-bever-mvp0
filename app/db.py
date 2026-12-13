# -*- coding: utf-8 -*-
"""База данных MVP-0: SQLite, файл wha.db рядом с приложением."""
import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "wha.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    place TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    is_paid INTEGER NOT NULL DEFAULT 0,
    is_hidden INTEGER NOT NULL DEFAULT 0,   -- «снять с доски» без удаления данных
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS marks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    acq_count INTEGER,              -- 0/1/2+ знакомых среди идущих на момент отметки
    variant TEXT,                   -- 'names' | 'counter' | NULL (не было знакомых)
    num_going INTEGER,              -- сколько всего шло на момент отметки
    created TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(event_id, user_id),
    CHECK(acq_count IN (0, 1, 2) OR acq_count IS NULL),
    CHECK(variant IN ('names', 'counter') OR variant IS NULL),
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS assignments (      -- A/B: назначается при открытии события, если есть знакомые среди идущих
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    variant TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(event_id, user_id),
    CHECK(variant IN ('names', 'counter')),
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS acquaintances (    -- «кого знаешь лично» (граф строится из ответов)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,        -- кто ответил
    known_user_id INTEGER NOT NULL,  -- кого назвал
    created TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(event_id, user_id, known_user_id),
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(user_id) REFERENCES users(id),
    FOREIGN KEY(known_user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,            -- 'qr' | 'steward' | 'survey'
    created TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(event_id, user_id),
    CHECK(source IN ('qr', 'steward', 'survey')),
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS surveys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    attended INTEGER NOT NULL,       -- 1 да / 0 нет
    arranged INTEGER NOT NULL DEFAULT 2,  -- 0 нет, 1 да, 2 не помню
    arranged_where TEXT NOT NULL DEFAULT '',
    home_area TEXT NOT NULL DEFAULT '',   -- «откуда ехал»: район/станция (ковариата расстояния)
    created TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(event_id, user_id),
    CHECK(attended IN (0, 1)),
    CHECK(arranged IN (0, 1, 2)),
    FOREIGN KEY(event_id) REFERENCES events(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);
"""


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    # WAL: при штурме QR в момент начала события десятки одновременных записей
    # не падают «database is locked» (режим журнала персистентный, ставится один раз)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    # миграции баз, созданных до появления колонок (CREATE TABLE IF NOT EXISTS
    # новую колонку в существующую таблицу не добавит)
    for ddl in ("ALTER TABLE surveys ADD COLUMN home_area TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE events ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0"):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass  # колонка уже есть
    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print("База инициализирована:", DB_PATH)
