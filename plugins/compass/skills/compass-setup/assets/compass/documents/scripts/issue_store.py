"""Store issue changes behind the Markdown register in the project's shared SQLite database."""

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path


DATABASE = "phase-gates.sqlite3"
MISMATCH = "課題管理表と phase-gates.sqlite3 の版が一致しません。対応する2ファイルを確認してください。"
SCHEMA = """CREATE TABLE IF NOT EXISTS issue_log_revisions (
    seq INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE, parent TEXT NOT NULL, payload TEXT NOT NULL,
    source_sha TEXT NOT NULL, document_sha TEXT NOT NULL, published INTEGER NOT NULL CHECK (published IN (0, 1))
)"""


def revision_hash(parent, source_sha, payload):
    return hashlib.sha256(f"{parent}:{source_sha}:{payload}".encode()).hexdigest()


@dataclass
class Revision:
    parent: str
    payload: str
    source_sha: str
    token: str

    @classmethod
    def from_changes(cls, parent, current_updates, new_events, source_sha=""):
        data = [current_updates, new_events]
        if not parent:
            # Independently created ledgers may contain identical initial rows and operation IDs.
            data.append({"ledger_id": uuid.uuid4().hex})
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return cls(parent, payload, source_sha, revision_hash(parent, source_sha, payload))


def has_revisions(conn):
    """Identify this store, including its schema, for readers sharing the gate database."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='issue_log_revisions'").fetchone():
        return False
    tip = conn.execute("SELECT token, parent, payload, source_sha, document_sha, published FROM issue_log_revisions "
                       "ORDER BY seq DESC LIMIT 1").fetchone()
    if tip and tip[0] != revision_hash(tip[1], tip[3], tip[2]):
        raise ValueError(MISMATCH)
    return tip is not None


@contextmanager
def readonly(path):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as conn:
            yield conn
    except (sqlite3.Error, TypeError, KeyError) as exc:
        raise ValueError(MISMATCH) from exc


def load(database: Path, token: str):
    """Read the published version, including a durable change whose Markdown was just installed."""
    if database.is_file():
        with readonly(database) as conn:
            conn.execute("BEGIN")
            if has_revisions(conn):
                tip, parent, published = conn.execute(
                    "SELECT token, parent, published FROM issue_log_revisions ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                if token != tip and (published or token != parent):
                    raise ValueError(MISMATCH)
                if not token:  # First write was interrupted before it published any Markdown.
                    return None
                current, events, previous = {}, [], ""
                for version, parent, payload, source_sha in conn.execute(
                        "SELECT token, parent, payload, source_sha FROM issue_log_revisions ORDER BY seq"):
                    if previous != parent or version != revision_hash(parent, source_sha, payload):
                        raise ValueError(MISMATCH)
                    data = json.loads(payload)
                    if not isinstance(data, list) or len(data) not in (2, 3):
                        raise ValueError(MISMATCH)
                    updates, additions = data[:2]
                    for group in (updates, additions):
                        if not isinstance(group, list):
                            raise ValueError(MISMATCH)
                        for row in group:
                            if not isinstance(row, dict) or "課題 ID" not in row or not all(
                                    isinstance(value, str) for value in row.values()):
                                raise ValueError(MISMATCH)
                    for row in updates:
                        current[row["課題 ID"]] = row
                    events.extend(additions)
                    if version == token:
                        return list(current.values()), events, token == tip and not published
                    previous = version
    if token:
        raise ValueError(MISMATCH)
    return None


def stage(database: Path, change: Revision, document_sha: str):
    """Commit the new data before publishing its marker. The old marker still selects the old data."""
    with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(SCHEMA)
        tip = conn.execute("SELECT token, parent, published FROM issue_log_revisions ORDER BY seq DESC LIMIT 1").fetchone()
        if tip and not tip[2]:
            if change.parent == tip[0]:  # A crash after os.replace left a visible, valid revision.
                conn.execute("UPDATE issue_log_revisions SET published=1 WHERE token=?", (tip[0],))
            elif change.parent == tip[1]:  # The previous attempt never installed its Markdown.
                conn.execute("DELETE FROM issue_log_revisions WHERE token=? AND published=0", (tip[0],))
            else:
                raise ValueError(MISMATCH)
        parent = conn.execute("SELECT token FROM issue_log_revisions ORDER BY seq DESC LIMIT 1").fetchone()
        if change.parent != (parent[0] if parent else ""):
            raise ValueError(MISMATCH)
        conn.execute("INSERT INTO issue_log_revisions(token,parent,payload,source_sha,document_sha,published) "
                     "VALUES(?,?,?,?,?,0)", (change.token, change.parent, change.payload, change.source_sha, document_sha))


def published(database, token):
    with closing(sqlite3.connect(database, timeout=15)) as conn, conn:
        changed = conn.execute("UPDATE issue_log_revisions SET published=1 WHERE token=?", (token,))
        if changed.rowcount != 1:
            raise ValueError(MISMATCH)


def matches_conversion(database, token, source_sha, document_sha):
    with readonly(database) as conn:
        row = conn.execute("SELECT parent, source_sha, payload, document_sha FROM issue_log_revisions "
                           "WHERE token=? AND source_sha=? AND document_sha=?",
                           (token, source_sha, document_sha)).fetchone()
        return bool(row and token == revision_hash(row[0], row[1], row[2]))
