"""
SQLite storage per user — Telegram Email Sender Bot.
Stores provider config, from identity, current HTML letter, saved
templates, and a send log (no secrets in the log). API keys live only
in this local DB file (chmod 600) on the host; use /hapus to wipe.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

DB_PATH = os.environ.get(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "sender.db"),
)
_lock = threading.Lock()


def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            provider TEXT DEFAULT '',
            creds_json TEXT DEFAULT '{}',
            from_email TEXT DEFAULT '',
            from_name TEXT DEFAULT '',
            reply_to TEXT DEFAULT '',
            subject TEXT DEFAULT '',
            html TEXT DEFAULT '',
            html_name TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS templates(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            html TEXT NOT NULL,
            created_at TEXT DEFAULT ''
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS send_log(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            provider TEXT DEFAULT '',
            recipients TEXT DEFAULT '',
            subject TEXT DEFAULT '',
            status TEXT DEFAULT '',
            detail TEXT DEFAULT '',
            created_at TEXT DEFAULT ''
        )""")
    try:
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass


def _now():
    return datetime.now(timezone.utc).isoformat()


def get_user(user_id: int) -> dict:
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {"user_id": user_id, "provider": "", "creds": {}, "from_email": "",
                "from_name": "", "reply_to": "", "subject": "", "html": "", "html_name": ""}
    d = dict(row)
    try:
        d["creds"] = json.loads(d.pop("creds_json") or "{}")
    except Exception:
        d["creds"] = {}
    return d


def save_user(user_id: int, **fields):
    cur = get_user(user_id)
    cur.update(fields)
    with _lock, _conn() as c:
        c.execute(
            """INSERT INTO users(user_id, provider, creds_json, from_email, from_name,
                   reply_to, subject, html, html_name, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                   provider=excluded.provider, creds_json=excluded.creds_json,
                   from_email=excluded.from_email, from_name=excluded.from_name,
                   reply_to=excluded.reply_to, subject=excluded.subject,
                   html=excluded.html, html_name=excluded.html_name,
                   updated_at=excluded.updated_at""",
            (user_id, cur.get("provider", ""), json.dumps(cur.get("creds") or {}),
             cur.get("from_email", ""), cur.get("from_name", ""), cur.get("reply_to", ""),
             cur.get("subject", ""), cur.get("html", ""), cur.get("html_name", ""), _now()),
        )


def delete_user(user_id: int):
    with _lock, _conn() as c:
        c.execute("DELETE FROM users WHERE user_id=?", (user_id,))
        c.execute("DELETE FROM templates WHERE user_id=?", (user_id,))


def save_template(user_id: int, name: str, html: str) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO templates(user_id, name, html, created_at) VALUES(?,?,?,?)",
            (user_id, name[:80], html, _now()),
        )
        return cur.lastrowid


def list_templates(user_id: int):
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT id, name, created_at FROM templates WHERE user_id=? ORDER BY id DESC LIMIT 20",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_template(user_id: int, tpl_id: int):
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM templates WHERE user_id=? AND id=?", (user_id, tpl_id)
        ).fetchone()
    return dict(row) if row else None


def delete_template(user_id: int, tpl_id: int):
    with _lock, _conn() as c:
        c.execute("DELETE FROM templates WHERE user_id=? AND id=?", (user_id, tpl_id))


def log_send(user_id: int, provider: str, recipients: str, subject: str, status: str, detail: str = ""):
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO send_log(user_id, provider, recipients, subject, status, detail, created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (user_id, provider, recipients[:500], subject[:200], status, detail[:500], _now()),
        )


def recent_log(user_id: int, limit: int = 10):
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT * FROM send_log WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]
