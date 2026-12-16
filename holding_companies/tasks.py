from __future__ import annotations

import logging

from billiard.exceptions import SoftTimeLimitExceeded
from celery import Task

from app.config import get_settings
from app.services.documents import safe_filename
from app.services.yandex_disk import upload_product_matching_report
from holding_companies.celery_app import celery_app
from holding_companies.repository import HoldingJobRepository
from holding_companies.service import HoldingCompanyService


logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name="holding_companies.process_tender", max_retries=0)
def process_tender(self: Task, job_id: str) -> dict[str, object]:
    settings = get_settings()
    repository = HoldingJobRepository(settings)
    worker_execution_id = str(self.request.id or "")
    if not worker_execution_id:
        worker_execution_id = f"holding-worker:{job_id}"
    claim = repository.claim(job_id, worker_execution_id)
    if claim is None:
        return {"status": "skipped", "jobId": job_id}

    try:
        payload = claim.payload
        run = HoldingCompanyService(settings).run(payload)
        report_name = safe_filename(f"{payload.tenderId}.xlsx", "holding_tender.xlsx")
        warnings = list(run.result.warnings)
        report_yandex_path: str | None = None
        if settings.yandex_disk_token is not None:
            try:
                report_yandex_path = upload_product_matching_report(
                    settings,
                    filename=report_name,
                    content=run.workbook,
                    folder=settings.holding_companies_yandex_disk_autopodbor_path,
                ).remote_path
            except Exception as exc:
                logger.exception(
                    "holding_company_report_upload_failed",
                    extra={"event": {"jobId": job_id, "tenderId": payload.tenderId}},
                )
                warnings.append(f"YandexDiskUpload:{type(exc).__name__}")

        result = run.result.model_copy(update={"warnings": list(dict.fromkeys(warnings))})
        completed = repository.complete(
            job_id,
            worker_execution_id,
            result=result,
            report_file_name=report_name,
            report_yandex_path=report_yandex_path,
            warnings=result.warnings,
        )
        if not completed:
            return {"status": "skipped", "jobId": job_id}
        return {
            "status": "completed",
            "jobId": job_id,
            "reportYandexPath": report_yandex_path,
        }
    except SoftTimeLimitExceeded:
        repository.fail(job_id, worker_execution_id, "SoftTimeLimitExceeded")
        raise
    except Exception as exc:
        repository.fail(job_id, worker_execution_id, exc)
        logger.exception("holding_company_job_failed", extra={"event": {"jobId": job_id}})
        raise
    finally:
        repository.close()
