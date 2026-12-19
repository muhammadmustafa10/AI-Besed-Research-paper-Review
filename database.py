"""SQLite data layer. Every query is scoped to the signed-in supervisor (access control).

For persistent production use, swap this module for a hosted database (e.g. Postgres/Supabase);
Streamlit Community Cloud's local disk is ephemeral. The function signatures are the only
interface the rest of the app uses.
"""
import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  full_name TEXT NOT NULL,
  pw_hash BLOB NOT NULL,
  salt BLOB NOT NULL,
  failed_attempts INTEGER DEFAULT 0,
  locked_until TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS students(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  supervisor_id INTEGER NOT NULL REFERENCES users(id),
  name TEXT NOT NULL,
  department TEXT,
  academic_level TEXT,
  UNIQUE(supervisor_id, name, department)
);
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  supervisor_id INTEGER NOT NULL REFERENCES users(id),
  student_id INTEGER NOT NULL REFERENCES students(id),
  title TEXT NOT NULL,
  research_field TEXT,
  instructions TEXT,
  file_name TEXT,
  file_type TEXT,
  file_size INTEGER,
  file_sha256 TEXT,
  page_count INTEGER,
  word_count INTEGER,
  paper_text TEXT NOT NULL,
  status TEXT DEFAULT 'Pending',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER UNIQUE NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  supervisor_id INTEGER NOT NULL REFERENCES users(id),
  ai_json TEXT,
  ai_generated_at TEXT,
  supervisor_json TEXT,
  status TEXT DEFAULT 'AI analyzed',
  approved_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  supervisor_id INTEGER NOT NULL REFERENCES users(id),
  project_id INTEGER,
  action TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  supervisor_id INTEGER NOT NULL REFERENCES users(id),
  project_id INTEGER NOT NULL,
  file_name TEXT,
  review_status TEXT,
  sha256 TEXT,
  created_at TEXT NOT NULL
);
"""


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)


# ---------------------------------------------------------------- users
def _hash(pw: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def count_users() -> int:
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create_user(username, full_name, password):
    username = username.strip().lower()
    salt = os.urandom(16)
    try:
        with conn() as c:
            c.execute(
                "INSERT INTO users(username, full_name, pw_hash, salt, created_at) VALUES(?,?,?,?,?)",
                (username, full_name.strip(), _hash(password, salt), salt, _now()),
            )
    except sqlite3.IntegrityError:
        raise ValueError("That username is already taken.")


def authenticate(username, password):
    """Returns (user_dict | None, message). Locks the account after repeated failures."""
    username = (username or "").strip().lower()
    generic = "Invalid username or password."
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            _hash(password or "", os.urandom(16))  # equalise timing
            return None, generic
        if row["locked_until"] and datetime.fromisoformat(row["locked_until"]) > datetime.now(timezone.utc):
            return None, f"Account temporarily locked. Try again in {config.LOCKOUT_MINUTES} minutes."
        ok = hmac.compare_digest(_hash(password or "", row["salt"]), row["pw_hash"])
        if ok:
            c.execute("UPDATE users SET failed_attempts=0, locked_until=NULL WHERE id=?", (row["id"],))
            return {"id": row["id"], "username": row["username"], "full_name": row["full_name"]}, ""
        fails = row["failed_attempts"] + 1
        locked = None
        if fails >= config.MAX_FAILED_LOGINS:
            locked = (datetime.now(timezone.utc) + timedelta(minutes=config.LOCKOUT_MINUTES)).isoformat(timespec="seconds")
            fails = 0
        c.execute("UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?", (fails, locked, row["id"]))
        return None, generic


def change_password(uid, old, new):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row or not hmac.compare_digest(_hash(old, row["salt"]), row["pw_hash"]):
            raise ValueError("Current password is incorrect.")
        salt = os.urandom(16)
        c.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (_hash(new, salt), salt, uid))


# ---------------------------------------------------------------- history
def add_history(uid, project_id, action, detail=""):
    with conn() as c:
        c.execute(
            "INSERT INTO history(supervisor_id, project_id, action, detail, created_at) VALUES(?,?,?,?,?)",
            (uid, project_id, action, detail, _now()),
        )


def list_history(uid, limit=500):
    with conn() as c:
        rows = c.execute(
            """SELECT h.created_at, h.action, h.detail, h.project_id, p.title, s.name AS student
               FROM history h LEFT JOIN projects p ON p.id=h.project_id
               LEFT JOIN students s ON s.id=p.student_id
               WHERE h.supervisor_id=? ORDER BY h.id DESC LIMIT ?""",
            (uid, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- projects
def create_project(uid, student, department, level, title, field, instructions, file_meta, text):
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO students(supervisor_id, name, department, academic_level) VALUES(?,?,?,?)",
            (uid, student, department, level),
        )
        sid = c.execute(
            "SELECT id FROM students WHERE supervisor_id=? AND name=? AND department=?",
            (uid, student, department),
        ).fetchone()[0]
        c.execute("UPDATE students SET academic_level=? WHERE id=?", (level, sid))
        cur = c.execute(
            """INSERT INTO projects(supervisor_id, student_id, title, research_field, instructions,
               file_name, file_type, file_size, file_sha256, page_count, word_count, paper_text, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, sid, title, field, instructions, file_meta["name"], file_meta["type"], file_meta["size"],
             file_meta["sha256"], file_meta.get("pages"), file_meta.get("words"), text, _now()),
        )
        pid = cur.lastrowid
    add_history(uid, pid, "Paper uploaded", file_meta["name"])
    return pid


_PROJ_SQL = """SELECT p.*, s.name AS student_name, s.department, s.academic_level
               FROM projects p JOIN students s ON s.id=p.student_id"""


def list_projects(uid):
    with conn() as c:
        rows = c.execute(_PROJ_SQL + " WHERE p.supervisor_id=? ORDER BY p.id DESC", (uid,)).fetchall()
    return [dict(r) for r in rows]


def get_project(uid, pid):
    with conn() as c:
        r = c.execute(_PROJ_SQL + " WHERE p.supervisor_id=? AND p.id=?", (uid, pid)).fetchone()
    return dict(r) if r else None


def find_duplicate(uid, sha):
    with conn() as c:
        r = c.execute("SELECT id, title FROM projects WHERE supervisor_id=? AND file_sha256=?", (uid, sha)).fetchone()
    return dict(r) if r else None


def delete_project(uid, pid):
    with conn() as c:
        c.execute("DELETE FROM reviews WHERE project_id=? AND supervisor_id=?", (pid, uid))
        c.execute("DELETE FROM projects WHERE id=? AND supervisor_id=?", (pid, uid))
    add_history(uid, None, "Project deleted", f"project #{pid}")


def set_project_status(uid, pid, status):
    with conn() as c:
        c.execute("UPDATE projects SET status=? WHERE id=? AND supervisor_id=?", (status, pid, uid))


# ---------------------------------------------------------------- reviews
def save_ai_review(uid, pid, ai: dict):
    """Stores AI output (immutable record). Re-running replaces it and resets supervisor decisions."""
    now = _now()
    with conn() as c:
        c.execute(
            """INSERT INTO reviews(project_id, supervisor_id, ai_json, ai_generated_at, supervisor_json, status, updated_at)
               VALUES(?,?,?,?,NULL,'AI analyzed',?)
               ON CONFLICT(project_id) DO UPDATE SET ai_json=excluded.ai_json,
               ai_generated_at=excluded.ai_generated_at, supervisor_json=NULL,
               status='AI analyzed', approved_at=NULL, updated_at=excluded.updated_at""",
            (pid, uid, json.dumps(ai), now, now),
        )
    set_project_status(uid, pid, "AI analyzed")
    add_history(uid, pid, "AI analysis completed", ai.get("meta", {}).get("model", ""))


def get_review(uid, pid):
    with conn() as c:
        r = c.execute("SELECT * FROM reviews WHERE project_id=? AND supervisor_id=?", (pid, uid)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["ai"] = json.loads(d["ai_json"]) if d["ai_json"] else None
    d["supervisor"] = json.loads(d["supervisor_json"]) if d["supervisor_json"] else {}
    return d


def save_supervisor_review(uid, pid, sup: dict, approve=False):
    status = "Approved" if approve else "In review"
    now = _now()
    with conn() as c:
        c.execute(
            "UPDATE reviews SET supervisor_json=?, status=?, approved_at=?, updated_at=? WHERE project_id=? AND supervisor_id=?",
            (json.dumps(sup), status, now if approve else None, now, pid, uid),
        )
    set_project_status(uid, pid, "Reviewed" if approve else "In review")
    add_history(uid, pid, "Review approved" if approve else "Review draft saved", sup.get("final_decision", ""))


# ---------------------------------------------------------------- reports / stats
def log_report(uid, pid, file_name, status, sha):
    with conn() as c:
        c.execute(
            "INSERT INTO reports(supervisor_id, project_id, file_name, review_status, sha256, created_at) VALUES(?,?,?,?,?,?)",
            (uid, pid, file_name, status, sha, _now()),
        )
    add_history(uid, pid, "Report generated", f"{file_name} ({status})")


def list_reports(uid):
    with conn() as c:
        rows = c.execute(
            """SELECT r.created_at, r.file_name, r.review_status, p.title, s.name AS student
               FROM reports r JOIN projects p ON p.id=r.project_id JOIN students s ON s.id=p.student_id
               WHERE r.supervisor_id=? ORDER BY r.id DESC""",
            (uid,),
        ).fetchall()
    return [dict(r) for r in rows]


def stats(uid):
    with conn() as c:
        total = c.execute("SELECT COUNT(*) FROM projects WHERE supervisor_id=?", (uid,)).fetchone()[0]
        reviewed = c.execute("SELECT COUNT(*) FROM projects WHERE supervisor_id=? AND status='Reviewed'", (uid,)).fetchone()[0]
        analyzed = c.execute("SELECT COUNT(*) FROM projects WHERE supervisor_id=? AND status='AI analyzed'", (uid,)).fetchone()[0]
    return {"total": total, "reviewed": reviewed, "pending": total - reviewed, "ai_done": analyzed}
