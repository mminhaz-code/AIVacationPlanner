"""Unified SQLite store for API caching, LLM response caching, spend ledger, and cooldowns."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS api_cache (
    cache_key   TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    response    TEXT NOT NULL,
    created_at  REAL NOT NULL,
    ttl_seconds INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
    prompt_hash TEXT PRIMARY KEY,
    model_used  TEXT NOT NULL,
    parsed_json TEXT NOT NULL,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp         REAL NOT NULL,
    trip_id           TEXT,
    task_name         TEXT NOT NULL,
    model_id          TEXT NOT NULL,
    tier              TEXT NOT NULL,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    actual_cost_usd   REAL NOT NULL DEFAULT 0.0,
    status            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_cooldowns (
    model_id       TEXT PRIMARY KEY,
    cooldown_until REAL NOT NULL,
    reason         TEXT NOT NULL
);
"""


def make_cache_key(provider: str, params: Any) -> str:
    """Deterministic SHA-256 cache key for a provider + normalized JSON params."""
    serialized = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{provider}:{serialized}".encode("utf-8")).hexdigest()


class SQLiteStore:
    """Lightweight SQLite persistence layer for caching, spend control, and cooldowns."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------
    # External API Cache
    # ------------------------------------------------------------------
    def get_api_cache(self, provider: str, params: Any) -> Any | None:
        key = make_cache_key(provider, params)
        row = self._conn.execute(
            "SELECT response, created_at, ttl_seconds FROM api_cache WHERE cache_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        if time.time() - float(row["created_at"]) > int(row["ttl_seconds"]):
            self._conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (key,))
            self._conn.commit()
            return None
        return json.loads(row["response"])

    def set_api_cache(
        self, provider: str, params: Any, response: Any, ttl_seconds: int = 86400 * 30
    ) -> None:
        key = make_cache_key(provider, params)
        self._conn.execute(
            """
            INSERT INTO api_cache (cache_key, provider, response, created_at, ttl_seconds)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                response = excluded.response,
                created_at = excluded.created_at,
                ttl_seconds = excluded.ttl_seconds
            """,
            (key, provider, json.dumps(response, default=str), time.time(), ttl_seconds),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # LLM Response Cache
    # ------------------------------------------------------------------
    def get_llm_cache(self, prompt_hash: str) -> tuple[str, str] | None:
        """Returns (model_used, parsed_json) if cached, else None."""
        row = self._conn.execute(
            "SELECT model_used, parsed_json FROM llm_cache WHERE prompt_hash = ?",
            (prompt_hash,),
        ).fetchone()
        if row is None:
            return None
        return str(row["model_used"]), str(row["parsed_json"])

    def set_llm_cache(self, prompt_hash: str, model_used: str, parsed_json: str) -> None:
        self._conn.execute(
            """
            INSERT INTO llm_cache (prompt_hash, model_used, parsed_json, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(prompt_hash) DO UPDATE SET
                model_used = excluded.model_used,
                parsed_json = excluded.parsed_json,
                created_at = excluded.created_at
            """,
            (prompt_hash, model_used, parsed_json, time.time()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Spend Ledger
    # ------------------------------------------------------------------
    def record_llm_usage(
        self,
        *,
        task_name: str,
        model_id: str,
        tier: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        actual_cost_usd: float = 0.0,
        status: str = "success",
        trip_id: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO llm_usage (
                timestamp, trip_id, task_name, model_id, tier,
                prompt_tokens, completion_tokens, actual_cost_usd, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                time.time(),
                trip_id,
                task_name,
                model_id,
                tier,
                prompt_tokens,
                completion_tokens,
                actual_cost_usd,
                status,
            ),
        )
        self._conn.commit()

    def get_total_spend_usd(self, trip_id: str | None = None) -> float:
        if trip_id:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(actual_cost_usd), 0.0) AS total FROM llm_usage WHERE trip_id = ?",
                (trip_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(actual_cost_usd), 0.0) AS total FROM llm_usage"
            ).fetchone()
        return float(row["total"]) if row else 0.0

    def get_usage_summary(self, trip_id: str | None = None) -> list[dict[str, Any]]:
        if trip_id:
            rows = self._conn.execute(
                """
                SELECT model_id, tier, status,
                       COUNT(*) AS calls,
                       SUM(prompt_tokens) AS prompt_tokens,
                       SUM(completion_tokens) AS completion_tokens,
                       SUM(actual_cost_usd) AS cost_usd
                FROM llm_usage
                WHERE trip_id = ?
                GROUP BY model_id, tier, status
                ORDER BY tier, calls DESC
                """,
                (trip_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT model_id, tier, status,
                       COUNT(*) AS calls,
                       SUM(prompt_tokens) AS prompt_tokens,
                       SUM(completion_tokens) AS completion_tokens,
                       SUM(actual_cost_usd) AS cost_usd
                FROM llm_usage
                GROUP BY model_id, tier, status
                ORDER BY tier, calls DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Model Cooldowns (Circuit Breaker)
    # ------------------------------------------------------------------
    def set_model_cooldown(self, model_id: str, cooldown_seconds: int, reason: str) -> None:
        until = time.time() + cooldown_seconds
        self._conn.execute(
            """
            INSERT INTO model_cooldowns (model_id, cooldown_until, reason)
            VALUES (?, ?, ?)
            ON CONFLICT(model_id) DO UPDATE SET
                cooldown_until = excluded.cooldown_until,
                reason = excluded.reason
            """,
            (model_id, until, reason),
        )
        self._conn.commit()

    def is_model_in_cooldown(self, model_id: str) -> bool:
        row = self._conn.execute(
            "SELECT cooldown_until FROM model_cooldowns WHERE model_id = ?",
            (model_id,),
        ).fetchone()
        if row is None:
            return False
        if time.time() >= float(row["cooldown_until"]):
            self._conn.execute("DELETE FROM model_cooldowns WHERE model_id = ?", (model_id,))
            self._conn.commit()
            return False
        return True

    def clear_cooldown(self, model_id: str) -> None:
        self._conn.execute("DELETE FROM model_cooldowns WHERE model_id = ?", (model_id,))
        self._conn.commit()
