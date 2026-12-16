from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import Settings
from holding_companies.models import HoldingTenderInput, HoldingTenderResult


@dataclass(frozen=True)
class HoldingJobClaim:
    job_id: str
    attempt: int
    payload: HoldingTenderInput


class HoldingJobRepository:
    """Durable PostgreSQL state for holding-company tender jobs.

    Unlike the former shared-volume JSON store, API and Celery workers may run
    on different hosts and can safely race on the same idempotency key.
    """

    def __init__(self, settings: Settings) -> None:
        self._pool = ConnectionPool(
            conninfo=settings.postgres_dsn.get_secret_value(),
            min_size=settings.postgres_pool_min_size,
            max_size=settings.postgres_pool_max_size,
            kwargs={
                "autocommit": False,
                "row_factory": dict_row,
                "connect_timeout": settings.postgres_connect_timeout_seconds,
            },
            open=False,
        )

    def open(self) -> None:
        self._pool.open(wait=True)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[Connection[Any]]:
        if self._pool.closed:
            self.open()
        with self._pool.connection() as connection:
            yield connection

    def ping(self) -> bool:
        try:
            with self.connection() as connection, connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                return cursor.fetchone() is not None
        except Exception:
            return False

    @staticmethod
    def idempotency_key(payload: HoldingTenderInput) -> str:
        explicit = str(payload.idempotencyKey or "").strip()
        if explicit:
            return explicit
        fingerprint = json.dumps(
            {
                "tenderId": payload.tenderId,
                "emailText": payload.emailText,
                "attachmentName": payload.attachmentName,
                "attachmentText": payload.attachmentText,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"content-sha256:{hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()}"

    def create_or_get(
        self,
        *,
        job_id: str,
        payload: HoldingTenderInput,
    ) -> tuple[dict[str, Any], bool]:
        key = self.idempotency_key(payload)
        payload_json = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False)
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO holding_company_jobs (
                    job_id, idempotency_key, tender_id, input_json, status
                ) VALUES (%s, %s, %s, %s::jsonb, 'queued')
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING *
                """,
                (job_id, key, payload.tenderId, payload_json),
            )
            row = cursor.fetchone()
            created = row is not None
            if row is None:
                cursor.execute(
                    "SELECT * FROM holding_company_jobs WHERE idempotency_key = %s",
                    (key,),
                )
                row = cursor.fetchone()
            connection.commit()
        if row is None:
            raise RuntimeError("holding_company_job_create_or_get_failed")
        return dict(row), created

    def claim(self, job_id: str, worker_execution_id: str) -> HoldingJobClaim | None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE holding_company_jobs
                SET status = 'processing',
                    attempt = attempt + 1,
                    worker_execution_id = %s,
                    started_at = NOW(),
                    finished_at = NULL,
                    error_type = NULL,
                    error_message = NULL,
                    updated_at = NOW()
                WHERE job_id = %s
                  AND status = 'queued'
                RETURNING job_id, attempt, input_json
                """,
                (worker_execution_id, job_id),
            )
            row = cursor.fetchone()
            connection.commit()
        if row is None:
            return None
        return HoldingJobClaim(
            job_id=str(row["job_id"]),
            attempt=int(row["attempt"]),
            payload=HoldingTenderInput.model_validate(row["input_json"]),
        )

    def mark_queue_error(self, job_id: str, error_type: str) -> None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE holding_company_jobs
                SET error_type = %s, error_message = %s, updated_at = NOW()
                WHERE job_id = %s AND status = 'queued'
                """,
                (error_type[:256], "Celery task was not published", job_id),
            )
            connection.commit()

    def requeue_failed(self, job_id: str) -> bool:
        """Allow n8n to retry the same mailbox message after a failed run."""

        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE holding_company_jobs
                SET status = 'queued',
                    worker_execution_id = NULL,
                    error_type = NULL,
                    error_message = NULL,
                    started_at = NULL,
                    finished_at = NULL,
                    updated_at = NOW()
                WHERE job_id = %s AND status = 'failed'
                RETURNING job_id
                """,
                (job_id,),
            )
            changed = cursor.fetchone() is not None
            connection.commit()
        return changed

    def complete(
        self,
        job_id: str,
        worker_execution_id: str,
        *,
        result: HoldingTenderResult,
        report_file_name: str,
        report_yandex_path: str | None,
        warnings: list[str],
    ) -> bool:
        result_json = json.dumps(result.model_dump(mode="json"), ensure_ascii=False, default=str)
        warnings_json = json.dumps(warnings[:100], ensure_ascii=False)
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE holding_company_jobs
                SET status = 'completed',
                    result_json = %s::jsonb,
                    report_file_name = %s,
                    report_yandex_path = %s,
                    warnings = %s::jsonb,
                    error_type = NULL,
                    error_message = NULL,
                    finished_at = NOW(),
                    updated_at = NOW()
                WHERE job_id = %s
                  AND status = 'processing'
                  AND worker_execution_id = %s
                RETURNING job_id
                """,
                (
                    result_json,
                    report_file_name,
                    report_yandex_path,
                    warnings_json,
                    job_id,
                    worker_execution_id,
                ),
            )
            changed = cursor.fetchone() is not None
            connection.commit()
        return changed

    def fail(self, job_id: str, worker_execution_id: str, error: BaseException | str) -> bool:
        error_type = type(error).__name__ if isinstance(error, BaseException) else str(error)
        message = str(error).strip() if isinstance(error, BaseException) else ""
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE holding_company_jobs
                SET status = 'failed',
                    error_type = %s,
                    error_message = %s,
                    finished_at = NOW(),
                    updated_at = NOW()
                WHERE job_id = %s
                  AND status = 'processing'
                  AND worker_execution_id = %s
                RETURNING job_id
                """,
                (error_type[:256], message[:10_000] or None, job_id, worker_execution_id),
            )
            changed = cursor.fetchone() is not None
            connection.commit()
        return changed

    def state(self, job_id: str) -> dict[str, Any] | None:
        with self.connection() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT * FROM holding_company_jobs WHERE job_id = %s", (job_id,))
            row = cursor.fetchone()
        return dict(row) if row is not None else None

    def result(self, job_id: str) -> HoldingTenderResult | None:
        state = self.state(job_id)
        payload = state.get("result_json") if state else None
        return HoldingTenderResult.model_validate(payload) if payload is not None else None

    @staticmethod
    def public_state(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "jobId": state.get("job_id"),
            "tenderId": state.get("tender_id"),
            "status": state.get("status"),
            "attempt": state.get("attempt"),
            "createdAt": state.get("created_at"),
            "updatedAt": state.get("updated_at"),
            "startedAt": state.get("started_at"),
            "finishedAt": state.get("finished_at"),
            "reportFileName": state.get("report_file_name"),
            "reportYandexPath": state.get("report_yandex_path"),
            "warnings": state.get("warnings") or [],
            "errorType": state.get("error_type"),
        }
