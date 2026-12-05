"""Small SQLite layer. Every query is tied to a user id, so students only ever see their own data."""
import json
import os
import sqlite3
import time
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "letsaplus.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(telegram_id INTEGER PRIMARY KEY, first_name TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS outlines(id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE, name TEXT, course TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS outline_topics(id INTEGER PRIMARY KEY AUTOINCREMENT,
  outline_id INTEGER NOT NULL REFERENCES outlines(id) ON DELETE CASCADE, pos INTEGER, title TEXT, keywords_json TEXT);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
  outline_id INTEGER NOT NULL REFERENCES outlines(id) ON DELETE CASCADE, topic_id INTEGER, kind TEXT, source TEXT,
  text TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS shared_notes(id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE, course TEXT, topic_title TEXT, kind TEXT,
  text TEXT, helpful INTEGER DEFAULT 0, reports INTEGER DEFAULT 0, status TEXT DEFAULT 'active', created_at REAL);
CREATE TABLE IF NOT EXISTS note_feedback(note_id INTEGER NOT NULL REFERENCES shared_notes(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE, kind TEXT, PRIMARY KEY(note_id, user_id, kind));
CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE, name TEXT, created_at REAL,
  outline_id INTEGER REFERENCES outlines(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS slides(id INTEGER PRIMARY KEY AUTOINCREMENT,
  subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE, slide_no INTEGER, text TEXT,
  topic_id INTEGER REFERENCES outline_topics(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY AUTOINCREMENT,
  subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE, topic TEXT, difficulty TEXT, fact TEXT);
CREATE TABLE IF NOT EXISTS variants(id INTEGER PRIMARY KEY AUTOINCREMENT,
  fact_id INTEGER NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
  type TEXT, question TEXT, answer TEXT, options_json TEXT, explanation TEXT);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
  minutes INTEGER, questions_json TEXT, current_index INTEGER DEFAULT 0, score INTEGER DEFAULT 0,
  state TEXT DEFAULT 'active', deadline REAL, message_id INTEGER, started_at REAL);
CREATE TABLE IF NOT EXISTS answers(id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  fact_id INTEGER, variant_id INTEGER, topic TEXT, correct INTEGER, seconds REAL);
"""

SESSION_FIELDS = {"current_index", "score", "state", "deadline", "message_id"}


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)  # e.g. /var/data on Render
    with db() as c:
        c.executescript(SCHEMA)
        _migrate(c)


def _migrate(c):
    """Adds the new columns to a database made by an older version of the bot."""
    def cols(table):
        return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    if "outline_id" not in cols("subjects"):
        c.execute("ALTER TABLE subjects ADD COLUMN outline_id INTEGER REFERENCES outlines(id) ON DELETE SET NULL")
    if "topic_id" not in cols("slides"):
        c.execute("ALTER TABLE slides ADD COLUMN topic_id INTEGER REFERENCES outline_topics(id) ON DELETE SET NULL")


def upsert_user(telegram_id, first_name):
    """Save the user. Returns True if this is their first time."""
    with db() as c:
        existed = c.execute("SELECT 1 FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()
        c.execute("INSERT INTO users(telegram_id, first_name, created_at) VALUES(?,?,?) "
                  "ON CONFLICT(telegram_id) DO UPDATE SET first_name=excluded.first_name",
                  (telegram_id, first_name, time.time()))
    return not existed


def user_snapshot(user_id):
    """A few facts about the student's state, used to make the greeting feel personal."""
    with db() as c:
        subjects = c.execute("SELECT COUNT(*) FROM subjects WHERE user_id = ?", (user_id,)).fetchone()[0]
        open_s = c.execute("SELECT current_index, questions_json FROM sessions WHERE user_id=? "
                           "AND state IN ('active','paused') ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
        done = c.execute("SELECT score, questions_json FROM sessions WHERE user_id=? AND state='done' "
                         "ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    return {"subjects": subjects,
            "paused": {"index": open_s["current_index"], "total": len(json.loads(open_s["questions_json"]))} if open_s else None,
            "last": (done["score"], len(json.loads(done["questions_json"]))) if done else None}


# ---------- subjects, slides, facts ----------
def add_subject(user_id, name, slide_texts, fact_items):
    """Save a subject, its slide text and its fact bank in one go. Returns the subject id."""
    with db() as c:
        sid = c.execute("INSERT INTO subjects(user_id, name, created_at) VALUES(?,?,?)",
                        (user_id, name, time.time())).lastrowid
        c.executemany("INSERT INTO slides(subject_id, slide_no, text) VALUES(?,?,?)",
                      [(sid, i + 1, t) for i, t in enumerate(slide_texts)])
        for it in fact_items:
            fid = c.execute("INSERT INTO facts(subject_id, topic, difficulty, fact) VALUES(?,?,?,?)",
                            (sid, it["topic"], it["difficulty"], it["fact"])).lastrowid
            for v in it["variants"]:
                c.execute("INSERT INTO variants(fact_id, type, question, answer, options_json, explanation) "
                          "VALUES(?,?,?,?,?,?)",
                          (fid, v["type"], v["question"], v["answer"], json.dumps(v["options"]), v["explanation"]))
    return sid


def list_subjects(user_id):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT s.id, s.name, s.outline_id, (SELECT COUNT(*) FROM facts f WHERE f.subject_id = s.id) AS facts "
            "FROM subjects s WHERE s.user_id = ? ORDER BY s.id", (user_id,))]


def get_subject_text(user_id, subject_id):
    with db() as c:
        rows = c.execute("SELECT sl.text FROM slides sl JOIN subjects s ON s.id = sl.subject_id "
                         "WHERE s.user_id = ? AND s.id = ? ORDER BY sl.slide_no", (user_id, subject_id)).fetchall()
    return "\n\n".join(r["text"] for r in rows)


def load_facts(user_id, subject_ids):
    if not subject_ids:
        return [], {}
    marks = ",".join("?" * len(subject_ids))
    args = [user_id, *subject_ids]
    with db() as c:
        facts = [dict(r) for r in c.execute(
            f"SELECT f.id, f.topic, f.difficulty, f.fact FROM facts f JOIN subjects s ON s.id = f.subject_id "
            f"WHERE s.user_id = ? AND s.id IN ({marks}) ORDER BY f.id", args)]
        variants = {}
        for r in c.execute(
                f"SELECT v.* FROM variants v JOIN facts f ON f.id = v.fact_id JOIN subjects s ON s.id = f.subject_id "
                f"WHERE s.user_id = ? AND s.id IN ({marks}) ORDER BY v.id", args):
            d = dict(r)
            d["options"] = json.loads(d.pop("options_json") or "[]")
            variants.setdefault(d["fact_id"], []).append(d)
    return facts, variants


# ---------- course outlines and notes ----------
def add_outline(user_id, name, course, topics):
    with db() as c:
        oid = c.execute("INSERT INTO outlines(user_id, name, course, created_at) VALUES(?,?,?,?)",
                        (user_id, name, course, time.time())).lastrowid
        for i, t in enumerate(topics, 1):
            c.execute("INSERT INTO outline_topics(outline_id, pos, title, keywords_json) VALUES(?,?,?,?)",
                      (oid, i, t["title"], json.dumps(t.get("keywords", []))))
    return oid


def list_outlines(user_id):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, name, course FROM outlines WHERE user_id = ? ORDER BY id", (user_id,))]


def get_outline(user_id, outline_id):
    """The outline with its topics. Each topic has 'slides': how many of the student's slides sit under it."""
    with db() as c:
        o = c.execute("SELECT id, name, course FROM outlines WHERE id = ? AND user_id = ?", (outline_id, user_id)).fetchone()
        if not o:
            return None
        counts = {r[0]: r[1] for r in c.execute(
            "SELECT sl.topic_id, COUNT(*) FROM slides sl JOIN subjects s ON s.id = sl.subject_id "
            "WHERE s.user_id = ? AND s.outline_id = ? AND sl.topic_id IS NOT NULL GROUP BY sl.topic_id", (user_id, outline_id))}
        topics = [{"id": r["id"], "pos": r["pos"], "title": r["title"], "keywords": json.loads(r["keywords_json"] or "[]"),
                   "slides": counts.get(r["id"], 0)}
                  for r in c.execute("SELECT * FROM outline_topics WHERE outline_id = ? ORDER BY pos", (outline_id,))]
    return {**dict(o), "topics": topics}


def link_subject(user_id, subject_id, outline_id, matcher_factory):
    """Link a subject to an outline (or unlink it if it is already linked). The matcher sorts the subject's
    slides, and relabels its quiz facts, under the outline's topics. matcher_factory(slide_texts) builds the matcher.
    Returns None if not found."""
    with db() as c:
        s = c.execute("SELECT outline_id FROM subjects WHERE id = ? AND user_id = ?", (subject_id, user_id)).fetchone()
        o = c.execute("SELECT id FROM outlines WHERE id = ? AND user_id = ?", (outline_id, user_id)).fetchone()
        if not s or not o:
            return None
        for old in {s["outline_id"], outline_id} - {None}:
            c.execute("DELETE FROM notes WHERE outline_id = ?", (old,))  # saved notes are out of date now
        if s["outline_id"] == outline_id:
            c.execute("UPDATE subjects SET outline_id = NULL WHERE id = ?", (subject_id,))
            c.execute("UPDATE slides SET topic_id = NULL WHERE subject_id = ?", (subject_id,))
            return {"linked": False}
        c.execute("UPDATE subjects SET outline_id = ? WHERE id = ?", (outline_id, subject_id))
        titles = {r["id"]: r["title"] for r in c.execute("SELECT id, title FROM outline_topics WHERE outline_id = ?", (outline_id,))}
        matched = 0
        slide_rows = c.execute("SELECT id, text FROM slides WHERE subject_id = ?", (subject_id,)).fetchall()
        matcher = matcher_factory([r["text"] for r in slide_rows])
        for r in slide_rows:
            tid = matcher(r["text"])
            matched += tid is not None
            c.execute("UPDATE slides SET topic_id = ? WHERE id = ?", (tid, r["id"]))
        for r in c.execute("SELECT id, fact FROM facts WHERE subject_id = ?", (subject_id,)).fetchall():
            tid = matcher(r["fact"])
            if tid:
                c.execute("UPDATE facts SET topic = ? WHERE id = ?", (titles[tid], r["id"]))
        return {"linked": True, "matched": matched, "total": len(slide_rows)}


def topic_slides(user_id, outline_id, topic_id):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT s.name, sl.slide_no, sl.text FROM slides sl JOIN subjects s ON s.id = sl.subject_id "
            "WHERE s.user_id = ? AND s.outline_id = ? AND sl.topic_id = ? ORDER BY s.id, sl.slide_no",
            (user_id, outline_id, topic_id))]


def load_topic_facts(user_id, outline_id, topic_title):
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM subjects WHERE user_id = ? AND outline_id = ?", (user_id, outline_id))]
    facts, variants = load_facts(user_id, ids)
    facts = [f for f in facts if f["topic"] == topic_title]
    keep = {f["id"] for f in facts}
    return facts, {k: v for k, v in variants.items() if k in keep}


def get_note(user_id, outline_id, topic_id, kind, source):
    with db() as c:
        r = c.execute("SELECT text FROM notes WHERE user_id=? AND outline_id=? AND topic_id=? AND kind=? AND source=?",
                      (user_id, outline_id, topic_id, kind, source)).fetchone()
    return r["text"] if r else None


def save_note(user_id, outline_id, topic_id, kind, source, text):
    with db() as c:
        c.execute("DELETE FROM notes WHERE user_id=? AND outline_id=? AND topic_id=? AND kind=? AND source=?",
                  (user_id, outline_id, topic_id, kind, source))
        c.execute("INSERT INTO notes(user_id, outline_id, topic_id, kind, source, text, created_at) VALUES(?,?,?,?,?,?,?)",
                  (user_id, outline_id, topic_id, kind, source, text, time.time()))


def remove_outline(user_id, outline_id):
    with db() as c:
        c.execute("DELETE FROM outlines WHERE id = ? AND user_id = ?", (outline_id, user_id))


# ---------- shared notes library (only what a student chooses to share) ----------
SHARE_LIMIT_PER_USER = 50
SHARE_REPORT_LIMIT = int(os.getenv("SHARE_REPORT_LIMIT", "3"))  # this many different reports hide a note


def share_note(owner_id, course, topic_title, kind, text):
    """Publish a summary (never the student's files). Replaces their earlier copy of the same topic.
    Returns the new id, or None if they have reached the limit."""
    with db() as c:
        c.execute("DELETE FROM shared_notes WHERE owner_id=? AND course=? AND topic_title=? AND kind=?",
                  (owner_id, course, topic_title, kind))
        if c.execute("SELECT COUNT(*) FROM shared_notes WHERE owner_id=?", (owner_id,)).fetchone()[0] >= SHARE_LIMIT_PER_USER:
            return None
        return c.execute("INSERT INTO shared_notes(owner_id, course, topic_title, kind, text, created_at) VALUES(?,?,?,?,?,?)",
                         (owner_id, course, topic_title, kind, text, time.time())).lastrowid


def my_shared(user_id):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, course, topic_title, kind, helpful, status FROM shared_notes WHERE owner_id=? ORDER BY id DESC", (user_id,))]


def unshare(user_id, note_id):
    with db() as c:
        return c.execute("DELETE FROM shared_notes WHERE id=? AND owner_id=?", (note_id, user_id)).rowcount > 0


def shared_candidates(user_id, limit=400):
    """Other students' active shared notes (not the text itself), best-liked first."""
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, course, topic_title, kind, helpful FROM shared_notes WHERE status='active' AND owner_id != ? "
            "ORDER BY helpful DESC, id DESC LIMIT ?", (user_id, limit))]


def get_shared(note_id, viewer_id):
    with db() as c:
        r = c.execute("SELECT * FROM shared_notes WHERE id=? AND status='active' AND owner_id != ?", (note_id, viewer_id)).fetchone()
    return dict(r) if r else None


def shared_feedback(note_id, user_id, kind):
    """kind is 'helpful' or 'report'. One answer per student per note. Returns False if it didn't count."""
    if kind not in ("helpful", "report"):
        return False
    with db() as c:
        n = c.execute("SELECT owner_id FROM shared_notes WHERE id=? AND status='active'", (note_id,)).fetchone()
        if not n or n["owner_id"] == user_id:
            return False
        try:
            c.execute("INSERT INTO note_feedback(note_id, user_id, kind) VALUES(?,?,?)", (note_id, user_id, kind))
        except sqlite3.IntegrityError:
            return False
        col = "helpful" if kind == "helpful" else "reports"
        c.execute(f"UPDATE shared_notes SET {col} = {col} + 1 WHERE id=?", (note_id,))
        if kind == "report":
            c.execute("UPDATE shared_notes SET status='hidden' WHERE id=? AND reports >= ?", (note_id, SHARE_REPORT_LIMIT))
        return True


# ---------- sessions and answers ----------
def next_attempt(user_id):
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (user_id,)).fetchone()[0]


def create_session(user_id, minutes, questions):
    with db() as c:
        c.execute("UPDATE sessions SET state='abandoned' WHERE user_id=? AND state IN ('active','paused')", (user_id,))
        return c.execute("INSERT INTO sessions(user_id, minutes, questions_json, started_at) VALUES(?,?,?,?)",
                         (user_id, minutes, json.dumps(questions), time.time())).lastrowid


def get_session(session_id):
    with db() as c:
        r = c.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(r) if r else None


def get_active_session(user_id):
    with db() as c:
        r = c.execute("SELECT * FROM sessions WHERE user_id=? AND state IN ('active','paused') "
                      "ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    return dict(r) if r else None


def update_session(session_id, **fields):
    bad = set(fields) - SESSION_FIELDS
    if bad:
        raise ValueError(f"Cannot update {bad}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    with db() as c:
        c.execute(f"UPDATE sessions SET {sets} WHERE id = ?", [*fields.values(), session_id])


def record_answer(session_id, q, correct, seconds):
    with db() as c:
        c.execute("INSERT INTO answers(session_id, fact_id, variant_id, topic, correct, seconds) VALUES(?,?,?,?,?,?)",
                  (session_id, q["fact_id"], q["variant_id"], q["topic"], int(correct), seconds))


def session_topic_stats(session_id):
    with db() as c:
        return [(r[0], r[1], r[2] or 0) for r in c.execute(
            "SELECT topic, COUNT(*), SUM(correct) FROM answers WHERE session_id = ? GROUP BY topic", (session_id,))]


def progress(user_id):
    with db() as c:
        topics = [(r[0], r[1], r[2] or 0) for r in c.execute(
            "SELECT a.topic, COUNT(*), SUM(a.correct) FROM answers a JOIN sessions s ON s.id = a.session_id "
            "WHERE s.user_id = ? GROUP BY a.topic", (user_id,))]
        done = c.execute("SELECT COUNT(*) FROM sessions WHERE user_id=? AND state='done'", (user_id,)).fetchone()[0]
    return {"total": sum(t[1] for t in topics), "correct": sum(t[2] for t in topics),
            "sessions": done, "topics": topics}


def weak_and_seen(user_id):
    """Facts the student last got wrong (to bring back) and variants already shown (to vary wording)."""
    last, seen = {}, set()
    with db() as c:
        for r in c.execute("SELECT a.fact_id, a.variant_id, a.correct FROM answers a JOIN sessions s "
                           "ON s.id = a.session_id WHERE s.user_id = ? ORDER BY a.id", (user_id,)):
            last[r["fact_id"]] = r["correct"]
            seen.add(r["variant_id"])
    return {f for f, ok in last.items() if not ok}, seen


def delete_user_data(user_id):
    """Removes the user and, through ON DELETE CASCADE, everything they own."""
    with db() as c:
        c.execute("DELETE FROM users WHERE telegram_id = ?", (user_id,))


def backup(backup_dir, keep=7):
    """Make a safe copy of the database (SQLite's own backup, safe while the bot is running).
    Keeps the newest `keep` copies. Returns the new file's path."""
    os.makedirs(backup_dir, exist_ok=True)
    dest = os.path.join(backup_dir, time.strftime("letsaplus-%Y%m%d-%H%M%S.db"))
    src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.chmod(dest, 0o600)  # the copy holds student data: owner-only
    copies = sorted(f for f in os.listdir(backup_dir) if f.startswith("letsaplus-") and f.endswith(".db"))
    for old in copies[:-keep]:
        os.remove(os.path.join(backup_dir, old))
    return dest
