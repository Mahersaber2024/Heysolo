# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/store.py
import json
import sqlite3
import threading
import time
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    channel_id TEXT PRIMARY KEY, name TEXT, first_seen REAL, last_seen REAL,
    msgs INTEGER DEFAULT 0, points REAL DEFAULT 0, minutes INTEGER DEFAULT 0,
    last_daily TEXT DEFAULT '', vip INTEGER DEFAULT 0, warns INTEGER DEFAULT 0, note TEXT DEFAULT '',
    last_greet REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages(
    id TEXT PRIMARY KEY, ts REAL, stream_id INTEGER, channel_id TEXT, name TEXT, text TEXT, kind TEXT, amount REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
CREATE TABLE IF NOT EXISTS commands(
    name TEXT PRIMARY KEY, text TEXT, level INTEGER DEFAULT 0, cooldown INTEGER DEFAULT 10, uses INTEGER DEFAULT 0, aliases TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS quotes(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, author TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS streams(
    id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT, title TEXT, started REAL, ended REAL,
    peak_viewers INTEGER DEFAULT 0, msgs INTEGER DEFAULT 0, uniques INTEGER DEFAULT 0, super_total REAL DEFAULT 0, supers INTEGER DEFAULT 0,
    new_members INTEGER DEFAULT 0, actions INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else config.BASE / "ytlive.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args: tuple = ()):
        with self._lock:
            return self._db.execute(sql, args)

    def kv_get(self, key: str, default=None):
        row = self._q("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            return default

    def kv_set(self, key: str, value) -> None:
        self._q("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))

    def touch_user(self, channel_id: str, name: str, now: float | None = None) -> tuple[bool, dict]:
        now = now or time.time()
        row = self._q("SELECT * FROM users WHERE channel_id=?", (channel_id,)).fetchone()
        if not row:
            self._q("INSERT INTO users(channel_id,name,first_seen,last_seen,msgs) VALUES(?,?,?,?,1)", (channel_id, name, now, now))
            return True, self.user(channel_id)
        self._q("UPDATE users SET name=?, last_seen=?, msgs=msgs+1 WHERE channel_id=?", (name or row["name"], now, channel_id))
        return False, self.user(channel_id)

    def user(self, channel_id: str) -> dict:
        row = self._q("SELECT * FROM users WHERE channel_id=?", (channel_id,)).fetchone()
        return dict(row) if row else {}

    def find_user(self, name: str) -> dict:
        name = name.lstrip("@").strip()
        row = self._q("SELECT * FROM users WHERE lower(name)=lower(?) ORDER BY last_seen DESC LIMIT 1", (name,)).fetchone()
        return dict(row) if row else {}

    def add_points(self, channel_id: str, amount: float) -> float:
        self._q("UPDATE users SET points=MAX(0, points+?) WHERE channel_id=?", (amount, channel_id))
        row = self._q("SELECT points FROM users WHERE channel_id=?", (channel_id,)).fetchone()
        return float(row["points"]) if row else 0.0

    def add_minutes(self, channel_id: str, minutes: int = 1) -> None:
        self._q("UPDATE users SET minutes=minutes+? WHERE channel_id=?", (minutes, channel_id))

    def set_user(self, channel_id: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._q(f"UPDATE users SET {cols} WHERE channel_id=?", (*fields.values(), channel_id))

    def top(self, limit: int = 5, key: str = "points") -> list[dict]:
        if key not in ("points", "minutes", "msgs"):
            key = "points"
        return [dict(r) for r in self._q(f"SELECT * FROM users ORDER BY {key} DESC LIMIT ?", (limit,)).fetchall()]

    def rank(self, channel_id: str, key: str = "points") -> int:
        if key not in ("points", "minutes", "msgs"):
            key = "points"
        me = self._q(f"SELECT {key} AS v FROM users WHERE channel_id=?", (channel_id,)).fetchone()
        if not me:
            return 0
        return int(self._q(f"SELECT COUNT(*) AS n FROM users WHERE {key} > ?", (me["v"],)).fetchone()["n"]) + 1

    def user_count(self) -> int:
        return int(self._q("SELECT COUNT(*) AS n FROM users").fetchone()["n"])

    def log_message(self, stream_id: int, m) -> None:
        self._q("INSERT OR IGNORE INTO messages(id,ts,stream_id,channel_id,name,text,kind,amount) VALUES(?,?,?,?,?,?,?,?)",
                (m.id, m.ts, stream_id, m.channel_id, m.name, m.text, m.kind, m.amount))

    def recent_messages(self, limit: int = 50, stream_id: int | None = None) -> list[dict]:
        if stream_id:
            rows = self._q("SELECT * FROM messages WHERE stream_id=? ORDER BY ts DESC LIMIT ?", (stream_id, limit)).fetchall()
        else:
            rows = self._q("SELECT * FROM messages ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def prune(self, days: int = 30) -> None:
        self._q("DELETE FROM messages WHERE ts < ?", (time.time() - days * 86400,))
        self._q("DELETE FROM events WHERE ts < ?", (time.time() - days * 86400,))

    def commands(self) -> dict[str, dict]:
        out = {}
        for r in self._q("SELECT * FROM commands").fetchall():
            d = dict(r)
            try:
                d["aliases"] = json.loads(d.get("aliases") or "[]")
            except ValueError:
                d["aliases"] = []
            out[d["name"]] = d
        return out

    def set_command(self, name: str, text: str, level: int = 0, cooldown: int = 10, aliases: list | None = None) -> None:
        self._q("INSERT INTO commands(name,text,level,cooldown,aliases) VALUES(?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET text=excluded.text, level=excluded.level, cooldown=excluded.cooldown, aliases=excluded.aliases",
                (name, text, level, cooldown, json.dumps(aliases or [], ensure_ascii=False)))

    def del_command(self, name: str) -> bool:
        return self._q("DELETE FROM commands WHERE name=?", (name,)).rowcount > 0

    def bump_command(self, name: str) -> None:
        self._q("UPDATE commands SET uses=uses+1 WHERE name=?", (name,))

    def add_quote(self, text: str, author: str) -> int:
        cur = self._q("INSERT INTO quotes(text,author,ts) VALUES(?,?,?)", (text, author, time.time()))
        return int(cur.lastrowid)

    def quote(self, qid: int | None = None) -> dict:
        if qid:
            row = self._q("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
        else:
            row = self._q("SELECT * FROM quotes ORDER BY RANDOM() LIMIT 1").fetchone()
        return dict(row) if row else {}

    def del_quote(self, qid: int) -> bool:
        return self._q("DELETE FROM quotes WHERE id=?", (qid,)).rowcount > 0

    def quote_count(self) -> int:
        return int(self._q("SELECT COUNT(*) AS n FROM quotes").fetchone()["n"])

    def stream_begin(self, video_id: str, title: str) -> int:
        row = self._q("SELECT id FROM streams WHERE video_id=? AND ended IS NULL ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
        if row:
            return int(row["id"])
        cur = self._q("INSERT INTO streams(video_id,title,started) VALUES(?,?,?)", (video_id, title, time.time()))
        return int(cur.lastrowid)

    def stream_update(self, sid: int, **fields) -> None:
        if not sid or not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._q(f"UPDATE streams SET {cols} WHERE id=?", (*fields.values(), sid))

    def stream_incr(self, sid: int, **fields) -> None:
        if not sid or not fields:
            return
        cols = ", ".join(f"{k}={k}+?" for k in fields)
        self._q(f"UPDATE streams SET {cols} WHERE id=?", (*fields.values(), sid))

    def stream(self, sid: int) -> dict:
        row = self._q("SELECT * FROM streams WHERE id=?", (sid,)).fetchone()
        return dict(row) if row else {}

    def stream_uniques(self, sid: int) -> int:
        return int(self._q("SELECT COUNT(DISTINCT channel_id) AS n FROM messages WHERE stream_id=?", (sid,)).fetchone()["n"])

    def streams(self, limit: int = 10) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM streams ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    def event(self, kind: str, data: dict) -> None:
        self._q("INSERT INTO events(ts,kind,data) VALUES(?,?,?)", (time.time(), kind, json.dumps(data, ensure_ascii=False)))

    def events(self, kind: str | None = None, limit: int = 20) -> list[dict]:
        if kind:
            rows = self._q("SELECT * FROM events WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit)).fetchall()
        else:
            rows = self._q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
