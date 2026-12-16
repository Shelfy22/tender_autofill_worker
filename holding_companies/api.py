from __future__ import annotations

import hmac
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator, cast

import redis
from fastapi import Depends, FastAPI, Header, HTTPException, status

from app.config import get_settings
from holding_companies.celery_app import celery_app
from holding_companies.models import HoldingTenderInput, HoldingTenderResult
from holding_companies.repository import HoldingJobRepository
from holding_companies.settings import get_holding_runtime_settings


runtime = get_holding_runtime_settings()
redis_client = redis.Redis.from_url(runtime.redis_url)
repository = HoldingJobRepository(get_settings())


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    repository.open()
    try:
        yield
    finally:
        repository.close()
        redis_client.close()


app = FastAPI(
    title="Holding Companies Tender Processor",
    version="0.1.0",
    lifespan=lifespan,
)


def authorize(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    if runtime.api_key is None:
        return
    if not x_api_key or not hmac.compare_digest(runtime.api_key, x_api_key):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


@app.get("/health")
def health() -> dict[str, str]:
    if not redis_client.ping():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Redis unavailable")
    if not repository.ping():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="PostgreSQL unavailable")
    return {"status": "ok"}


@app.post("/jobs", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(authorize)])
def create_job(payload: HoldingTenderInput) -> dict[str, object]:
    job_id = str(uuid.uuid4())
    try:
        state, created = repository.create_or_get(job_id=job_id, payload=payload)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Holding tender job was not saved: {type(exc).__name__}",
        ) from exc

    stored_job_id = str(state["job_id"])
    requeued = state["status"] == "failed" and repository.requeue_failed(stored_job_id)
    if requeued:
        state = repository.state(stored_job_id) or state
    # A retry may reach us after Redis accepted no task (or before the first
    # queued task starts). Publishing a duplicate is safe: the worker's atomic
    # PostgreSQL claim lets exactly one task process the tender.
    if created or state["status"] == "queued":
        try:
            celery_app.send_task(
                "holding_companies.process_tender",
                args=[stored_job_id],
                task_id=str(uuid.uuid4()),
                queue=runtime.celery_queue,
            )
        except Exception as exc:
            repository.mark_queue_error(stored_job_id, f"QueuePublish:{type(exc).__name__}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Holding tender task was not queued: {type(exc).__name__}",
            ) from exc

    return {
        "jobId": stored_job_id,
        "status": state["status"],
        "duplicate": not created,
        "requeued": requeued,
        "statusUrl": f"/jobs/{stored_job_id}",
        "resultUrl": f"/jobs/{stored_job_id}/result",
        "reportUrl": f"/jobs/{stored_job_id}/report",
    }


@app.get("/jobs/{job_id}", dependencies=[Depends(authorize)])
def get_job(job_id: str) -> dict[str, object]:
    state = repository.state(job_id)
    if state is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return repository.public_state(state)


@app.get("/jobs/{job_id}/result", response_model=HoldingTenderResult, dependencies=[Depends(authorize)])
def get_result(job_id: str) -> HoldingTenderResult:
    state = repository.state(job_id)
    result = repository.result(job_id)
    if state is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if state.get("status") != "completed" or result is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Result is not ready")
    return result


@app.get("/jobs/{job_id}/report", dependencies=[Depends(authorize)])
def get_report_location(job_id: str) -> dict[str, str | None]:
    """Return report metadata; the workbook itself is delivered to Yandex Disk."""

    state = repository.state(job_id)
    if state is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if state.get("status") != "completed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report is not ready")
    return {
        "fileName": cast(str | None, state.get("report_file_name")),
        "yandexDiskPath": cast(str | None, state.get("report_yandex_path")),
    }
