"""SQLite WAL database manager and atomic JSON utilities for ski_resort_rank."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator


class QuotaVersionConflict(RuntimeError):
    """Raised when optimistic version checking fails during WAL policy updates."""

    def __init__(self, target: str, expected_ver: int, actual_ver: int) -> None:
        self.target = target
        self.expected_ver = expected_ver
        self.actual_ver = actual_ver
        super().__init__(
            f"Version conflict on {target}: expected {expected_ver}, actual {actual_ver}"
        )


class ContributionReconciliationError(RuntimeError):
    """Raised when a slate's per-resort contribution decomposition fails audit reconciliation."""

    def __init__(self, request_id: str, mismatch_ids: tuple[str, ...]) -> None:
        self.request_id = request_id
        self.mismatch_ids = mismatch_ids
        super().__init__(
            f"Contribution reconciliation failed for request {request_id}: "
            f"mismatched resorts {list(mismatch_ids)}"
        )


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_canonical_json(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def read_json_doc(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def safe_replace_json(dest_path: str | Path, payload: Any) -> Path:
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_file = tempfile.mkstemp(prefix=".ski_tmp_", suffix=".json", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_file, dest)
    except Exception:
        if os.path.exists(tmp_file):
            os.unlink(tmp_file)
        raise
    return dest


class ResortStateDB:
    """WAL-enabled SQLite persistence for lift capacity, piste quotas, and rank audit logs."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_tables()

    def open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_tables(self) -> None:
        conn = self.open_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS quota_policy_versions (
                    version INTEGER PRIMARY KEY,
                    checksum TEXT NOT NULL,
                    shares_json TEXT NOT NULL,
                    decay_params_json TEXT NOT NULL,
                    author TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lift_fence_versions (
                    version INTEGER PRIMARY KEY,
                    checksum TEXT NOT NULL,
                    rules_json TEXT NOT NULL,
                    resorts_json TEXT NOT NULL,
                    author TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS policy_pointers (
                    pointer_name TEXT PRIMARY KEY,
                    active_version INTEGER NOT NULL,
                    checksum TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ski_decision_audit_log (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    quota_version INTEGER NOT NULL,
                    lift_version INTEGER NOT NULL,
                    pass_intent TEXT NOT NULL,
                    skill_tier TEXT NOT NULL,
                    status_code TEXT NOT NULL,
                    ranked_json TEXT NOT NULL,
                    rejected_json TEXT NOT NULL,
                    conservation_ok INTEGER NOT NULL,
                    metrics_json TEXT NOT NULL,
                    decision_hash TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ski_audit_req ON ski_decision_audit_log(request_id);
                """
            )
            # Migrate legacy audit tables in place: contribution reconciliation audit metadata.
            existing_cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(ski_decision_audit_log);").fetchall()
            }
            if "contribution_ok" not in existing_cols:
                conn.execute(
                    "ALTER TABLE ski_decision_audit_log "
                    "ADD COLUMN contribution_ok INTEGER NOT NULL DEFAULT 1;"
                )
            if "contribution_mismatch_json" not in existing_cols:
                conn.execute(
                    "ALTER TABLE ski_decision_audit_log "
                    "ADD COLUMN contribution_mismatch_json TEXT NOT NULL DEFAULT '[]';"
                )
        finally:
            conn.close()

    @contextmanager
    def run_locked_transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextmanager
    def read_session(self) -> Iterator[sqlite3.Connection]:
        conn = self.open_conn()
        try:
            yield conn
        finally:
            conn.close()

    def wal_status(self) -> str:
        with self.read_session() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]) if row else "unknown"
