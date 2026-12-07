"""Private Assistant state. The Hennery database is never opened here."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from runner import Problem, private_dir


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        raise Problem("invalid_request_key")
    return value


class Store:
    def __init__(self, directory):
        self.directory = private_dir(directory)
        self.path = self.directory / "assistant.sqlite"
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)  # Before this process opens its first SQLite connection.
        except FileExistsError:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Problem("assistant_database_must_be_private_and_owned")
        # WAL initialization needs a separate lock: concurrent PRAGMA
        # journal_mode upgrades may return SQLITE_BUSY without busy_timeout.
        fd = os.open(self.directory / "schema.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.db() as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    db.executescript(Path(__file__).with_name("schema.sql").read_text())
                elif version != 1:
                    raise Problem("unsupported_assistant_schema")
                db.execute("INSERT OR IGNORE INTO meta VALUES('installation',?)", (encoded(str(uuid.uuid4())),))
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def db(self, write=False):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get(self, name, default=None):
        with self.db() as db:
            row = db.execute("SELECT body FROM meta WHERE key=?", (name,)).fetchone()
            return json.loads(row[0]) if row else default

    def put(self, name, value):
        with self.db(True) as db:
            db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET body=excluded.body", (name, encoded(value)))

    def enqueue(self, request_key, text, kind="user"):
        key(request_key)
        if kind not in {"user", "startup", "worker", "watch"} or not isinstance(text, str) or not text.strip() or len(text.encode()) > 24000:
            raise Problem("invalid_inbox_message")
        checksum = digest([kind, text])
        with self.db(True) as db:
            prior = db.execute("SELECT * FROM inbox WHERE request_key=?", (request_key,)).fetchone()
            if prior:
                if prior["digest"] != checksum:
                    raise Problem("request_key_conflict")
                return dict(prior)
            is_automation = kind in {"worker", "watch"}
            pending = db.execute("""SELECT count(*) FROM inbox
                WHERE state NOT IN ('completed','failed','cancelled','not_delivered')
                AND (kind IN ('worker','watch')) = ?""", (is_automation,)).fetchone()[0]
            if pending >= 100:
                raise Problem("assistant_inbox_full")
            now = time.time()
            cursor = db.execute("INSERT INTO inbox(request_key,kind,body,digest,created_at,updated_at) VALUES(?,?,?,?,?,?)", (request_key, kind, text, checksum, now, now))
            return dict(db.execute("SELECT * FROM inbox WHERE id=?", (cursor.lastrowid,)).fetchone())

    def next_inbox(self, *, automation_grant_id=None, include_blocked=False):
        with self.db() as db:
            row = db.execute("""SELECT * FROM inbox
                WHERE state NOT IN ('completed','failed','cancelled','not_delivered')
                AND (state <> 'automation_blocked' OR ?1 OR
                     (json_extract(command,'$.automation_grant_id') = ?2 AND updated_at <= ?3))
                ORDER BY CASE
                    WHEN ?1 THEN 0
                    WHEN state = 'automation_blocked' THEN 2
                    WHEN kind IN ('worker','watch') AND EXISTS
                         (SELECT 1 FROM inbox WHERE state = 'automation_blocked') THEN 1
                    ELSE 0 END, id LIMIT 1""", (include_blocked, automation_grant_id, time.time() - 60)).fetchone()
            return dict(row) if row else None

    def defer_automation_inbox(self, ident, code):
        with self.db(True) as db:
            db.execute("UPDATE inbox SET state='automation_blocked',error=?,updated_at=? WHERE id=?",
                (code, time.time(), ident))

    def blocked_automation_inbox_count(self):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM inbox WHERE state='automation_blocked'").fetchone()[0]

    def inbox(self, request_key):
        with self.db() as db:
            row = db.execute("SELECT * FROM inbox WHERE request_key=?", (key(request_key),)).fetchone()
            if not row:
                raise Problem("not_found")
            return dict(row)

    def inbox_receipt(self, ident, receipt):
        with self.db(True) as db:
            db.execute("UPDATE inbox SET receipt=?,state=?,error=?,updated_at=? WHERE id=?", (encoded(receipt), receipt["state"], receipt.get("code"), time.time(), ident))

    def inbox_command(self, ident, args):
        with self.db(True) as db:
            row = db.execute("SELECT command FROM inbox WHERE id=?", (ident,)).fetchone()
            if row[0] is not None:
                return json.loads(row[0])
            db.execute("UPDATE inbox SET command=? WHERE id=?", (encoded(args), ident))
            return args

    def worker_reserve(self, request_key, tool, args):
        key(request_key)
        checksum = digest([tool, args])
        with self.db(True) as db:
            prior = db.execute("SELECT * FROM worker_requests WHERE request_key=?", (request_key,)).fetchone()
            if prior:
                if prior["digest"] != checksum:
                    raise Problem("request_key_conflict")
                return dict(prior)
            if db.execute("SELECT count(*) FROM worker_requests").fetchone()[0] >= 2000:
                raise Problem("worker_receipt_capacity_reached")
            now = time.time()
            db.execute("INSERT INTO worker_requests(request_key,tool,args,digest,created_at,updated_at) VALUES(?,?,?,?,?,?)", (request_key, tool, encoded(args), checksum, now, now))
            return dict(db.execute("SELECT * FROM worker_requests WHERE request_key=?", (request_key,)).fetchone())

    def worker(self, request_key=None, operation_id=None):
        with self.db() as db:
            if request_key is not None:
                row = db.execute("SELECT * FROM worker_requests WHERE request_key=?", (key(request_key),)).fetchone()
            else:
                row = db.execute("SELECT * FROM worker_requests WHERE json_extract(receipt,'$.operation_id')=?", (operation_id,)).fetchone()
            if not row:
                raise Problem("unknown_worker_operation")
            return dict(row)

    def workers(self, unsettled=False):
        with self.db() as db:
            where = "WHERE state NOT IN ('completed','failed','cancelled','not_delivered') OR notified=''" if unsettled else ""
            ordering = "updated_at ASC LIMIT 20" if unsettled else "created_at DESC LIMIT 100"
            return [dict(row) for row in db.execute("SELECT * FROM worker_requests " + where + " ORDER BY " + ordering)]

    def worker_receipt(self, request_key, receipt):
        with self.db(True) as db:
            db.execute("UPDATE worker_requests SET receipt=?,state=?,error=?,updated_at=? WHERE request_key=?", (encoded(receipt), receipt["state"], receipt.get("code"), time.time(), request_key))

    def worker_failed(self, request_key, error):
        with self.db(True) as db:
            db.execute("UPDATE worker_requests SET state='failed',error=?,updated_at=? WHERE request_key=?", (error, time.time(), request_key))

    def worker_notified(self, request_key, state):
        with self.db(True) as db:
            db.execute("UPDATE worker_requests SET notified=? WHERE request_key=?", (state, request_key))

    def watch(self, ident):
        with self.db() as db:
            row = db.execute("SELECT * FROM watches WHERE id=?", (ident,)).fetchone()
            return dict(row) if row else {"id": ident, "last_event": None, "last_message": None}

    def watch_save(self, ident, event, message):
        with self.db(True) as db:
            db.execute("INSERT INTO watches VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET last_event=excluded.last_event,last_message=excluded.last_message", (ident, event, message))

    def commitments(self):
        with self.db() as db:
            return [{"id": row["id"], "version": row["version"], **json.loads(row["body"])} for row in db.execute("SELECT * FROM commitments ORDER BY updated_at DESC LIMIT 100")]

    def brief(self):
        return self.get("brief", {"version": 0, "text": "", "updated_at": None})

    def local_write(self, tool, args):
        expected = {"request_key", "expected_version", "text"} if tool == "assistant_brief_set" else {"request_key", "expected_version", "id", "commitment"}
        if set(args) != expected or type(args["expected_version"]) is not int or args["expected_version"] < 0:
            raise Problem("invalid_arguments")
        request_key = key(args["request_key"])
        checksum = digest([tool, args])
        with self.db(True) as db:
            prior = db.execute("SELECT * FROM local_writes WHERE request_key=?", (request_key,)).fetchone()
            if prior:
                if prior["digest"] != checksum:
                    raise Problem("request_key_conflict")
                return json.loads(prior["result"])
            if tool == "assistant_brief_set":
                text = args["text"]
                if not isinstance(text, str) or len(text.encode()) > 16000:
                    raise Problem("brief_too_large")
                row = db.execute("SELECT body FROM meta WHERE key='brief'").fetchone()
                old = json.loads(row[0]) if row else {"version": 0}
                if old["version"] != args["expected_version"]:
                    raise Problem("version_conflict")
                result = {"version": old["version"] + 1, "text": text, "updated_at": time.time()}
                db.execute("INSERT INTO meta VALUES('brief',?) ON CONFLICT(key) DO UPDATE SET body=excluded.body", (encoded(result),))
            elif tool == "assistant_commitment_set":
                ident = key(args["id"])
                row = db.execute("SELECT * FROM commitments WHERE id=?", (ident,)).fetchone()
                version = row["version"] if row else 0
                if version != args["expected_version"]:
                    raise Problem("version_conflict")
                body = args["commitment"]
                allowed = {"summary", "status", "next_action", "project", "evidence", "worker_request_key", "source_url"}
                if (not isinstance(body, dict) or set(body) - allowed
                    or not {"summary", "status", "next_action"} <= set(body)
                    or not all(isinstance(value, str) for value in body.values())
                    or body.get("status") not in {"open", "waiting", "done", "cancelled"}
                    or not isinstance(body.get("summary"), str) or not body["summary"].strip()
                    or not isinstance(body.get("next_action"), str) or len(encoded(body).encode()) > 8000):
                    raise Problem("invalid_commitment")
                if body["status"] == "done" and not body.get("evidence", "").strip():
                    raise Problem("completion_requires_evidence")
                db.execute("INSERT INTO commitments VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,body=excluded.body,updated_at=excluded.updated_at", (ident, version + 1, encoded(body), time.time()))
                result = {"id": ident, "version": version + 1, **body}
            else:
                raise Problem("unknown_local_write")
            db.execute("INSERT INTO local_writes VALUES(?,?,?)", (request_key, checksum, encoded(result)))
            return result
