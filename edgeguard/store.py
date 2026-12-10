"""SQLite WAL Store (Single Lock + BEGIN IMMEDIATE via asyncio.to_thread)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Literal

from edgeguard.config import (
    BASE_DIR,
    FALLBACK_DB_PATH,
    SSD_DB_PATH,
    SSD_MOUNT_POINT,
    logger,
    utc_now_iso,
)


class SQLiteStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.db_path: Path = FALLBACK_DB_PATH
        self.storage_mode: Literal["ssd", "sd_fallback"] = "sd_fallback"
        self._conn: sqlite3.Connection | None = None

    def _resolve_db_path_sync(self) -> tuple[Path, Literal["ssd", "sd_fallback"]]:
        # 3 retry-uri la 1s pentru /mnt/ssd la boot
        for attempt in range(1, 4):
            if os.path.ismount(str(SSD_MOUNT_POINT)):
                try:
                    SSD_MOUNT_POINT.mkdir(parents=True, exist_ok=True)
                    probe_file = SSD_MOUNT_POINT / ".edgeguard_write_probe"
                    probe_file.write_text("ok", encoding="utf-8")
                    probe_file.unlink(missing_ok=True)
                    logger.info("Stocare SSD detectată pe %s (încercarea %d/3).", SSD_DB_PATH, attempt)
                    return SSD_DB_PATH, "ssd"
                except OSError as exc:
                    logger.warning("SSD montat dar inscriptibil eșuat (%d/3): %s", attempt, exc)
            else:
                logger.info("/mnt/ssd nu este montat (încercarea %d/3)...", attempt)
            if attempt < 3:
                time.sleep(1.0)

        # Fallback automat pe /var/lib/edge_guard/events.db
        try:
            FALLBACK_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            logger.warning("Fallback stocare activat pe %s.", FALLBACK_DB_PATH)
            return FALLBACK_DB_PATH, "sd_fallback"
        except OSError as exc:
            local_fallback = BASE_DIR / "events.db"
            logger.warning(
                "Nu s-a putut crea %s (%s); se folosește fallback local %s.",
                FALLBACK_DB_PATH,
                exc,
                local_fallback,
            )
            return local_fallback, "sd_fallback"

    def _init_sync(self) -> None:
        with self._lock:
            self.db_path, self.storage_mode = self._resolve_db_path_sync()
            self._conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                isolation_level=None,  # Control explicit BEGIN IMMEDIATE
                check_same_thread=False,
            )
            self._conn.row_factory = sqlite3.Row
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")

            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        rule TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        message TEXT NOT NULL,
                        acknowledged INTEGER NOT NULL DEFAULT 0,
                        details_json TEXT
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_events_id_desc
                    ON events(id DESC);
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS alert_outbox (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        message TEXT NOT NULL,
                        snapshot_path TEXT,
                        status TEXT NOT NULL DEFAULT 'pending',
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        last_error TEXT,
                        created_at TEXT NOT NULL,
                        next_attempt_at REAL,
                        priority INTEGER NOT NULL DEFAULT 1
                    );
                    """
                )
                # Migrare idempotentă pentru bazele existente fără coloanele next_attempt_at / priority
                outbox_cols = {
                    str(r["name"])
                    for r in cur.execute("PRAGMA table_info(alert_outbox)").fetchall()
                }
                if "next_attempt_at" not in outbox_cols:
                    cur.execute("ALTER TABLE alert_outbox ADD COLUMN next_attempt_at REAL")
                if "priority" not in outbox_cols:
                    cur.execute(
                        "ALTER TABLE alert_outbox ADD COLUMN priority INTEGER NOT NULL DEFAULT 1"
                    )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_outbox_status_id
                    ON alert_outbox(status, id);
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_outbox_status_next_attempt
                    ON alert_outbox(status, next_attempt_at, id);
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_outbox_status_prio_id
                    ON alert_outbox(status, priority DESC, id ASC);
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS rfid_cards (
                        uid TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        role TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                # --- Panou Smart Home: notițe/sarcini, istoric senzori, setări cheie-valoare ---
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS notes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        kind TEXT NOT NULL DEFAULT 'todo',
                        title TEXT NOT NULL,
                        body TEXT NOT NULL DEFAULT '',
                        priority TEXT NOT NULL DEFAULT 'normal',
                        due_at TEXT,
                        done INTEGER NOT NULL DEFAULT 0,
                        reminded INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sensor_history (
                        ts INTEGER PRIMARY KEY,
                        temp_c REAL,
                        hum_pct REAL,
                        gas_raw INTEGER,
                        pir INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS kv_settings (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                # --- Persoane fără cartelă (deblocare doar cu PIN personal, nivel utilizator) ---
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS persons (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'child',
                        pin_salt TEXT NOT NULL,
                        pin_hash TEXT NOT NULL,
                        pin_iterations INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                # --- Medicamente programate și dozele lor (istoric aderență) ---
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS medications (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        dose TEXT NOT NULL DEFAULT '',
                        notes TEXT NOT NULL DEFAULT '',
                        times_json TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS med_doses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        med_id INTEGER NOT NULL REFERENCES medications(id) ON DELETE CASCADE,
                        slot_date TEXT NOT NULL,
                        slot_time TEXT NOT NULL,
                        due_at TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        taken_at TEXT,
                        confirmed_by TEXT,
                        confirmed_via TEXT,
                        UNIQUE(med_id, slot_date, slot_time)
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_med_doses_date ON med_doses(slot_date, slot_time);"
                )
                # Migrare: medicamentele aparțin unei persoane (vârstnicul care intră cu PIN)
                med_cols = {str(r["name"]) for r in cur.execute("PRAGMA table_info(medications)").fetchall()}
                if "person_id" not in med_cols:
                    cur.execute("ALTER TABLE medications ADD COLUMN person_id INTEGER")
                # --- Telefoane asociate (aplicația mobilă); token-ul se păstrează doar ca hash SHA-256 ---
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS devices (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        token_hash TEXT NOT NULL UNIQUE,
                        mode TEXT NOT NULL DEFAULT 'normal',
                        created_at TEXT NOT NULL,
                        last_seen_at TEXT,
                        revoked INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                if "barcode" not in {
                    str(r["name"]) for r in cur.execute("PRAGMA table_info(medications)").fetchall()
                }:
                    cur.execute("ALTER TABLE medications ADD COLUMN barcode TEXT")
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def initialize(self) -> None:
        await asyncio.to_thread(self._init_sync)

    def _close_sync(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SQLiteStore nu este inițializat.")
        return self._conn

    def _insert_event_sync(
        self,
        timestamp: str,
        rule: str,
        severity: str,
        message: str,
        acknowledged: bool = False,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            details_json = json.dumps(details, ensure_ascii=False) if details else None
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    INSERT INTO events (timestamp, rule, severity, message, acknowledged, details_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (timestamp, rule, severity, message, 1 if acknowledged else 0, details_json),
                )
                event_id = int(cur.lastrowid or 0)
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
            return {
                "id": event_id,
                "timestamp": timestamp,
                "rule": rule,
                "severity": severity,
                "message": message,
                "acknowledged": acknowledged,
            }

    async def insert_event(
        self,
        rule: str,
        severity: str,
        message: str,
        acknowledged: bool = False,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._insert_event_sync,
            utc_now_iso(),
            rule,
            severity,
            message,
            acknowledged,
            details,
        )

    def _acknowledge_all_events_sync(self) -> int:
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute("UPDATE events SET acknowledged = 1 WHERE acknowledged = 0")
                updated = cur.rowcount
                cur.execute("COMMIT")
                return updated
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def acknowledge_all_events(self) -> int:
        return await asyncio.to_thread(self._acknowledge_all_events_sync)

    def _get_recent_events_sync(self, limit: int = 15) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT id, timestamp, rule, severity, message, acknowledged
                FROM events
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "id": int(r["id"]),
                    "timestamp": str(r["timestamp"]),
                    "rule": str(r["rule"]),
                    "severity": str(r["severity"]),
                    "message": str(r["message"]),
                    "acknowledged": bool(r["acknowledged"]),
                }
                for r in rows
            ]

    async def get_recent_events(self, limit: int = 15) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_recent_events_sync, limit)

    def _enqueue_outbox_sync(
        self, message: str, snapshot_path: str | None, created_at: str, priority: int = 1
    ) -> int:
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    INSERT INTO alert_outbox (
                        message, snapshot_path, status, retry_count, last_error, created_at, next_attempt_at, priority
                    )
                    VALUES (?, ?, 'pending', 0, NULL, ?, NULL, ?)
                    """,
                    (message, snapshot_path, created_at, int(priority)),
                )
                row_id = int(cur.lastrowid or 0)
                cur.execute("COMMIT")
                return row_id
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def enqueue_outbox(
        self, message: str, snapshot_path: str | None, priority: int = 1
    ) -> int:
        return await asyncio.to_thread(
            self._enqueue_outbox_sync, message, snapshot_path, utc_now_iso(), priority
        )

    def _fetch_pending_outbox_sync(
        self, limit: int = 10, now_ts: float | None = None
    ) -> list[dict[str, Any]]:
        due_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT id, message, snapshot_path, status, retry_count, last_error, created_at, next_attempt_at, priority
                FROM alert_outbox
                WHERE status = 'pending'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                ORDER BY priority DESC, id ASC
                LIMIT ?
                """,
                (due_ts, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    async def fetch_pending_outbox(
        self, limit: int = 10, now_ts: float | None = None
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._fetch_pending_outbox_sync, limit, now_ts)

    def _get_next_outbox_attempt_sync(self) -> float | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT MIN(next_attempt_at) AS next_ts
                FROM alert_outbox
                WHERE status = 'pending'
                  AND next_attempt_at IS NOT NULL
                """
            ).fetchone()
            if row is None or row["next_ts"] is None:
                return None
            return float(row["next_ts"])

    async def get_next_outbox_attempt(self) -> float | None:
        return await asyncio.to_thread(self._get_next_outbox_attempt_sync)

    def _update_outbox_row_sync(
        self,
        row_id: int,
        status: Literal["pending", "sent", "failed"],
        retry_count: int,
        last_error: str | None,
        next_attempt_at: float | None = None,
    ) -> None:
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    UPDATE alert_outbox
                    SET status = ?, retry_count = ?, last_error = ?, next_attempt_at = ?
                    WHERE id = ?
                    """,
                    (status, retry_count, last_error, next_attempt_at, row_id),
                )
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def update_outbox_row(
        self,
        row_id: int,
        status: Literal["pending", "sent", "failed"],
        retry_count: int,
        last_error: str | None,
        next_attempt_at: float | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._update_outbox_row_sync,
            row_id,
            status,
            retry_count,
            last_error,
            next_attempt_at,
        )

    def _reset_pending_outbox_backoff_sync(self) -> int:
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    "UPDATE alert_outbox SET next_attempt_at = NULL WHERE status = 'pending'"
                )
                updated = cur.rowcount
                cur.execute("COMMIT")
                return updated
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def reset_pending_outbox_backoff(self) -> int:
        return await asyncio.to_thread(self._reset_pending_outbox_backoff_sync)

    def _get_outbox_stats_sync(self) -> dict[str, Any]:
        with self._lock:
            conn = self._require_conn()
            pending = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alert_outbox WHERE status = 'pending'"
            ).fetchone()["cnt"]
            failed = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alert_outbox WHERE status = 'failed'"
            ).fetchone()["cnt"]
            last_sent_row = conn.execute(
                "SELECT created_at FROM alert_outbox WHERE status = 'sent' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            last_err_row = conn.execute(
                "SELECT last_error FROM alert_outbox WHERE last_error IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return {
                "pending_count": int(pending),
                "failed_count": int(failed),
                "last_sent_at": str(last_sent_row["created_at"]) if last_sent_row else None,
                "last_error": str(last_err_row["last_error"]) if last_err_row else None,
            }

    async def get_outbox_stats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._get_outbox_stats_sync)

    def _list_rfid_cards_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT uid, label, role, created_at
                FROM rfid_cards
                ORDER BY created_at DESC, uid ASC
                """
            ).fetchall()
            return [
                {
                    "uid": str(r["uid"]),
                    "label": str(r["label"]),
                    "role": str(r["role"]),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ]

    async def list_rfid_cards(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_rfid_cards_sync)

    def _get_rfid_card_sync(self, uid: str) -> dict[str, Any] | None:
        norm_uid = uid.strip().upper()
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT uid, label, role, created_at
                FROM rfid_cards
                WHERE uid = ?
                """,
                (norm_uid,),
            ).fetchone()
            if row is None:
                return None
            return {
                "uid": str(row["uid"]),
                "label": str(row["label"]),
                "role": str(row["role"]),
                "created_at": str(row["created_at"]),
            }

    async def get_rfid_card(self, uid: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_rfid_card_sync, uid)

    def _upsert_rfid_card_sync(
        self, uid: str, label: str, role: str, created_at: str
    ) -> dict[str, Any]:
        norm_uid = uid.strip().upper()
        clean_label = label.strip()
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    INSERT INTO rfid_cards (uid, label, role, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        label = excluded.label,
                        role = excluded.role,
                        created_at = excluded.created_at
                    """,
                    (norm_uid, clean_label, role, created_at),
                )
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
            return {
                "uid": norm_uid,
                "label": clean_label,
                "role": role,
                "created_at": created_at,
            }

    async def upsert_rfid_card(self, uid: str, label: str, role: str) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._upsert_rfid_card_sync, uid, label, role, utc_now_iso()
        )

    def _delete_rfid_card_sync(self, uid: str) -> bool:
        norm_uid = uid.strip().upper()
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute("DELETE FROM rfid_cards WHERE uid = ?", (norm_uid,))
                deleted = cur.rowcount > 0
                cur.execute("COMMIT")
                return deleted
            except Exception:
                cur.execute("ROLLBACK")
                raise

    async def delete_rfid_card(self, uid: str) -> bool:
        return await asyncio.to_thread(self._delete_rfid_card_sync, uid)

    def get_storage_metrics(self) -> dict[str, Any]:
        try:
            db_size_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
            usage = shutil.disk_usage(str(self.db_path.parent))
            disk_free_mb = int(usage.free / (1024 * 1024))
            disk_used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
        except OSError:
            db_size_bytes = 0
            disk_free_mb = 0
            disk_used_pct = 0.0

        return {
            "storage_mode": self.storage_mode,
            "db_path": str(self.db_path),
            "db_size_mb": round(db_size_bytes / (1024 * 1024), 2),
            "disk_free_mb": disk_free_mb,
            "disk_used_pct": disk_used_pct,
        }

    # =========================================================================
    # Panou Smart Home: setări cheie-valoare, istoric senzori, notițe & sarcini
    # =========================================================================

    def _execute_write_sync(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[int, int]:
        """Rulează o singură instrucțiune de scriere în tranzacție; întoarce (lastrowid, rowcount)."""
        with self._lock:
            conn = self._require_conn()
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(sql, params)
                result = (int(cur.lastrowid or 0), int(cur.rowcount))
                cur.execute("COMMIT")
                return result
            except Exception:
                cur.execute("ROLLBACK")
                raise

    def _kv_get_sync(self, key: str) -> Any:
        with self._lock:
            row = self._require_conn().execute(
                "SELECT value_json FROM kv_settings WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["value_json"])
        except ValueError:
            return None

    async def kv_get(self, key: str) -> Any:
        return await asyncio.to_thread(self._kv_get_sync, key)

    async def kv_set(self, key: str, value: Any) -> None:
        await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT INTO kv_settings (key, value_json, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
        )

    async def insert_history_sample(
        self,
        ts: int,
        temp_c: float | None,
        hum_pct: float | None,
        gas_raw: int | None,
        pir: bool,
    ) -> None:
        await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT OR REPLACE INTO sensor_history (ts, temp_c, hum_pct, gas_raw, pir)
            VALUES (?, ?, ?, ?, ?)
            """,
            (int(ts), temp_c, hum_pct, gas_raw, 1 if pir else 0),
        )

    async def prune_history(self, older_than_ts: int) -> int:
        _, count = await asyncio.to_thread(
            self._execute_write_sync, "DELETE FROM sensor_history WHERE ts < ?", (int(older_than_ts),)
        )
        return count

    def _get_history_sync(self, since_ts: int, bucket_sec: int) -> list[dict[str, Any]]:
        bucket_sec = max(60, int(bucket_sec))
        with self._lock:
            rows = self._require_conn().execute(
                """
                SELECT (ts / ?) * ? AS bucket,
                       AVG(temp_c) AS temp_c,
                       AVG(hum_pct) AS hum_pct,
                       AVG(gas_raw) AS gas_raw,
                       MAX(pir) AS pir,
                       COUNT(*) AS samples
                FROM sensor_history
                WHERE ts >= ?
                GROUP BY bucket
                ORDER BY bucket ASC
                """,
                (bucket_sec, bucket_sec, int(since_ts)),
            ).fetchall()
        return [
            {
                "ts": int(r["bucket"]),
                "temp_c": round(r["temp_c"], 1) if r["temp_c"] is not None else None,
                "hum_pct": round(r["hum_pct"], 1) if r["hum_pct"] is not None else None,
                "gas_raw": int(round(r["gas_raw"])) if r["gas_raw"] is not None else None,
                "pir": bool(r["pir"]),
                "samples": int(r["samples"]),
            }
            for r in rows
        ]

    async def get_history(self, since_ts: int, bucket_sec: int) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_history_sync, since_ts, bucket_sec)

    def _get_raw_history_sync(
        self, since_ts: int, until_ts: int | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            if until_ts is None:
                rows = conn.execute(
                    """
                    SELECT ts, temp_c, hum_pct, gas_raw, pir
                    FROM sensor_history
                    WHERE ts >= ?
                    ORDER BY ts ASC
                    """,
                    (int(since_ts),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT ts, temp_c, hum_pct, gas_raw, pir
                    FROM sensor_history
                    WHERE ts >= ? AND ts <= ?
                    ORDER BY ts ASC
                    """,
                    (int(since_ts), int(until_ts)),
                ).fetchall()
        return [
            {
                "ts": int(r["ts"]),
                "temp_c": float(r["temp_c"]) if r["temp_c"] is not None else None,
                "hum_pct": float(r["hum_pct"]) if r["hum_pct"] is not None else None,
                "gas_raw": int(r["gas_raw"]) if r["gas_raw"] is not None else None,
                "pir": bool(r["pir"]),
            }
            for r in rows
        ]

    async def get_raw_history(
        self, since_ts: int, until_ts: int | None = None
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_raw_history_sync, since_ts, until_ts)

    def _get_events_sync(self, limit: int, severity: str | None) -> list[dict[str, Any]]:
        sql = "SELECT id, timestamp, rule, severity, message, acknowledged FROM events"
        params: tuple[Any, ...] = ()
        if severity:
            sql += " WHERE severity = ?"
            params = (severity,)
        sql += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._require_conn().execute(sql, (*params, int(limit))).fetchall()
        return [
            {
                "id": int(r["id"]),
                "timestamp": str(r["timestamp"]),
                "rule": str(r["rule"]),
                "severity": str(r["severity"]),
                "message": str(r["message"]),
                "acknowledged": bool(r["acknowledged"]),
            }
            for r in rows
        ]

    async def get_events(self, limit: int = 100, severity: str | None = None) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_events_sync, limit, severity)

    @staticmethod
    def _note_row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "kind": str(r["kind"]),
            "title": str(r["title"]),
            "body": str(r["body"]),
            "priority": str(r["priority"]),
            "due_at": r["due_at"],
            "done": bool(r["done"]),
            "reminded": bool(r["reminded"]),
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }

    def _list_notes_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require_conn().execute(
                """
                SELECT * FROM notes
                ORDER BY done ASC,
                         CASE WHEN due_at IS NULL THEN 1 ELSE 0 END ASC,
                         due_at ASC,
                         CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END ASC,
                         id DESC
                """
            ).fetchall()
        return [self._note_row_to_dict(r) for r in rows]

    async def list_notes(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_notes_sync)

    def _get_note_sync(self, note_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._require_conn().execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return self._note_row_to_dict(row) if row is not None else None

    async def get_note(self, note_id: int) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_note_sync, note_id)

    async def create_note(
        self, kind: str, title: str, body: str, priority: str, due_at: str | None
    ) -> dict[str, Any]:
        now = utc_now_iso()
        note_id, _ = await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT INTO notes (kind, title, body, priority, due_at, done, reminded, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (kind, title, body, priority, due_at, now, now),
        )
        note = await self.get_note(note_id)
        assert note is not None
        return note

    async def update_note(self, note_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = ("kind", "title", "body", "priority", "due_at", "done", "reminded")
        sets: list[str] = []
        params: list[Any] = []
        for key in allowed:
            if key in fields:
                value = fields[key]
                if key in ("done", "reminded"):
                    value = 1 if value else 0
                sets.append(f"{key} = ?")
                params.append(value)
        if not sets:
            return await self.get_note(note_id)
        sets.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(note_id)
        _, count = await asyncio.to_thread(
            self._execute_write_sync, f"UPDATE notes SET {', '.join(sets)} WHERE id = ?", tuple(params)
        )
        if count == 0:
            return None
        return await self.get_note(note_id)

    async def delete_note(self, note_id: int) -> bool:
        _, count = await asyncio.to_thread(
            self._execute_write_sync, "DELETE FROM notes WHERE id = ?", (note_id,)
        )
        return count > 0

    def _list_due_reminders_sync(self, now_iso: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require_conn().execute(
                """
                SELECT * FROM notes
                WHERE done = 0 AND reminded = 0 AND due_at IS NOT NULL AND due_at <= ?
                ORDER BY due_at ASC
                """,
                (now_iso,),
            ).fetchall()
        return [self._note_row_to_dict(r) for r in rows]

    async def list_due_reminders(self, now_iso: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_due_reminders_sync, now_iso)

    # =========================================================================
    # Persoane fără cartelă (PIN personal) și medicamente / doze
    # =========================================================================

    def _query_sync(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._require_conn().execute(sql, params).fetchall()

    async def _query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return await asyncio.to_thread(self._query_sync, sql, params)

    async def list_persons(self, with_secret: bool = False) -> list[dict[str, Any]]:
        rows = await self._query("SELECT * FROM persons ORDER BY name COLLATE NOCASE ASC, id ASC")
        out: list[dict[str, Any]] = []
        for r in rows:
            item = {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "role": str(r["role"]),
                "created_at": str(r["created_at"]),
            }
            if with_secret:
                item.update(
                    pin_salt=str(r["pin_salt"]),
                    pin_hash=str(r["pin_hash"]),
                    pin_iterations=int(r["pin_iterations"]),
                )
            out.append(item)
        return out

    async def create_person(self, name: str, role: str, salt: str, pin_hash: str, iterations: int) -> dict[str, Any]:
        now = utc_now_iso()
        person_id, _ = await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT INTO persons (name, role, pin_salt, pin_hash, pin_iterations, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (name, role, salt, pin_hash, iterations, now),
        )
        return {"id": person_id, "name": name, "role": role, "created_at": now}

    async def update_person(self, person_id: int, fields: dict[str, Any]) -> bool:
        allowed = ("name", "role", "pin_salt", "pin_hash", "pin_iterations")
        sets = [f"{k} = ?" for k in allowed if k in fields]
        if not sets:
            return False
        params = tuple(fields[k] for k in allowed if k in fields) + (person_id,)
        _, count = await asyncio.to_thread(
            self._execute_write_sync, f"UPDATE persons SET {', '.join(sets)} WHERE id = ?", params
        )
        return count > 0

    async def claim_orphan_medications(self, person_id: int) -> int:
        """Medicamentele fără proprietar (create înainte de legarea de persoană) trec la vârstnic."""
        _, count = await asyncio.to_thread(
            self._execute_write_sync, "UPDATE medications SET person_id = ? WHERE person_id IS NULL", (person_id,)
        )
        return count

    async def archive_person_medications(self, person_id: int) -> int:
        _, count = await asyncio.to_thread(
            self._execute_write_sync,
            "UPDATE medications SET archived = 1, updated_at = ? WHERE person_id = ? AND archived = 0",
            (utc_now_iso(), person_id),
        )
        return count

    async def delete_person(self, person_id: int) -> bool:
        _, count = await asyncio.to_thread(self._execute_write_sync, "DELETE FROM persons WHERE id = ?", (person_id,))
        return count > 0

    # ------------------------------------------------------------ medicamente
    @staticmethod
    def _med_row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
        try:
            times = [str(t) for t in json.loads(r["times_json"])]
        except ValueError:
            times = []
        return {
            "id": int(r["id"]),
            "name": str(r["name"]),
            "dose": str(r["dose"]),
            "notes": str(r["notes"]),
            "times": sorted(times),
            "person_id": r["person_id"],
            "barcode": r["barcode"] if "barcode" in r.keys() else None,
            "archived": bool(r["archived"]),
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }

    async def list_medications(
        self, include_archived: bool = False, person_id: int | None = None
    ) -> list[dict[str, Any]]:
        where: list[str] = [] if include_archived else ["archived = 0"]
        params: tuple[Any, ...] = ()
        if person_id is not None:
            where.append("person_id = ?")
            params = (person_id,)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = await self._query(f"SELECT * FROM medications {clause} ORDER BY name COLLATE NOCASE ASC, id ASC", params)
        return [self._med_row_to_dict(r) for r in rows]

    async def get_medication(self, med_id: int) -> dict[str, Any] | None:
        rows = await self._query("SELECT * FROM medications WHERE id = ?", (med_id,))
        return self._med_row_to_dict(rows[0]) if rows else None

    async def create_medication(
        self, name: str, dose: str, notes: str, times: list[str], person_id: int | None = None
    ) -> dict[str, Any]:
        now = utc_now_iso()
        med_id, _ = await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT INTO medications (name, dose, notes, times_json, archived, created_at, updated_at, person_id)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (name, dose, notes, json.dumps(sorted(set(times))), now, now, person_id),
        )
        med = await self.get_medication(med_id)
        assert med is not None
        return med

    async def update_medication(self, med_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        for key in ("name", "dose", "notes", "archived", "person_id", "barcode"):
            if key in fields:
                sets.append(f"{key} = ?")
                params.append(int(fields[key]) if key == "archived" else fields[key])
        if "times" in fields:
            sets.append("times_json = ?")
            params.append(json.dumps(sorted(set(fields["times"]))))
        if sets:
            sets.append("updated_at = ?")
            params.append(utc_now_iso())
            params.append(med_id)
            await asyncio.to_thread(
                self._execute_write_sync, f"UPDATE medications SET {', '.join(sets)} WHERE id = ?", tuple(params)
            )
        return await self.get_medication(med_id)

    # ------------------------------------------------------------------ doze
    @staticmethod
    def _dose_row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
        keys = r.keys()
        return {
            "id": int(r["id"]),
            "med_id": int(r["med_id"]),
            "med_name": str(r["med_name"]) if "med_name" in keys else None,
            "med_dose": str(r["med_dose"]) if "med_dose" in keys else None,
            "person_id": r["person_id"] if "person_id" in keys else None,
            "slot_date": str(r["slot_date"]),
            "slot_time": str(r["slot_time"]),
            "due_at": str(r["due_at"]),
            "status": str(r["status"]),
            "taken_at": r["taken_at"],
            "confirmed_by": r["confirmed_by"],
            "confirmed_via": r["confirmed_via"],
        }

    _DOSE_SELECT = """
        SELECT d.*, m.name AS med_name, m.dose AS med_dose, m.person_id AS person_id
        FROM med_doses d JOIN medications m ON m.id = d.med_id
    """

    async def ensure_dose(self, med_id: int, slot_date: str, slot_time: str, due_at: str) -> bool:
        """Creează doza (pending) dacă nu există; întoarce True dacă a fost creată acum."""
        _, count = await asyncio.to_thread(
            self._execute_write_sync,
            """
            INSERT OR IGNORE INTO med_doses (med_id, slot_date, slot_time, due_at, status)
            VALUES (?, ?, ?, ?, 'pending')
            """,
            (med_id, slot_date, slot_time, due_at),
        )
        return count > 0

    async def get_dose(self, dose_id: int) -> dict[str, Any] | None:
        rows = await self._query(self._DOSE_SELECT + " WHERE d.id = ?", (dose_id,))
        return self._dose_row_to_dict(rows[0]) if rows else None

    async def find_dose(self, med_id: int, slot_date: str, slot_time: str) -> dict[str, Any] | None:
        rows = await self._query(
            self._DOSE_SELECT + " WHERE d.med_id = ? AND d.slot_date = ? AND d.slot_time = ?",
            (med_id, slot_date, slot_time),
        )
        return self._dose_row_to_dict(rows[0]) if rows else None

    async def list_doses(self, from_date: str, to_date: str) -> list[dict[str, Any]]:
        rows = await self._query(
            self._DOSE_SELECT + " WHERE d.slot_date >= ? AND d.slot_date <= ? ORDER BY d.slot_date, d.slot_time, m.name",
            (from_date, to_date),
        )
        return [self._dose_row_to_dict(r) for r in rows]

    async def list_pending_doses(self) -> list[dict[str, Any]]:
        rows = await self._query(self._DOSE_SELECT + " WHERE d.status = 'pending' ORDER BY d.due_at")
        return [self._dose_row_to_dict(r) for r in rows]

    async def set_dose_status(
        self, dose_id: int, status: str, taken_at: str | None = None, by: str | None = None, via: str | None = None
    ) -> bool:
        _, count = await asyncio.to_thread(
            self._execute_write_sync,
            "UPDATE med_doses SET status = ?, taken_at = ?, confirmed_by = ?, confirmed_via = ? WHERE id = ?",
            (status, taken_at, by, via, dose_id),
        )
        return count > 0

    # --------------------------------------------------------------- telefoane
    @staticmethod
    def _device_row(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "name": str(r["name"]),
            "mode": str(r["mode"]),
            "created_at": str(r["created_at"]),
            "last_seen_at": r["last_seen_at"],
            "revoked": bool(r["revoked"]),
        }

    async def create_device(self, name: str, token_hash: str, mode: str) -> dict[str, Any]:
        now = utc_now_iso()
        device_id, _ = await asyncio.to_thread(
            self._execute_write_sync,
            "INSERT INTO devices (name, token_hash, mode, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (name, token_hash, mode, now, now),
        )
        return {"id": device_id, "name": name, "mode": mode, "created_at": now, "last_seen_at": now, "revoked": False}

    async def get_device_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        rows = await self._query("SELECT * FROM devices WHERE token_hash = ? AND revoked = 0", (token_hash,))
        return self._device_row(rows[0]) if rows else None

    async def list_devices(self) -> list[dict[str, Any]]:
        rows = await self._query("SELECT * FROM devices WHERE revoked = 0 ORDER BY created_at DESC")
        return [self._device_row(r) for r in rows]

    async def update_device(self, device_id: int, fields: dict[str, Any]) -> bool:
        allowed = ("name", "mode", "last_seen_at", "revoked")
        sets = [f"{k} = ?" for k in allowed if k in fields]
        if not sets:
            return False
        params = tuple(int(fields[k]) if k == "revoked" else fields[k] for k in allowed if k in fields) + (device_id,)
        _, count = await asyncio.to_thread(
            self._execute_write_sync, f"UPDATE devices SET {', '.join(sets)} WHERE id = ?", params
        )
        return count > 0
