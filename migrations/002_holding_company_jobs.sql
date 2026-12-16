-- Durable state for closed holding-company tenders.  The service owns this
-- table; n8n only submits input and reads completed result_json rows.
CREATE TABLE IF NOT EXISTS holding_company_jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    tender_id TEXT NOT NULL,
    input_json JSONB NOT NULL,
    result_json JSONB,
    status TEXT NOT NULL DEFAULT 'queued',
    attempt INTEGER NOT NULL DEFAULT 0,
    worker_execution_id TEXT,
    report_file_name TEXT,
    report_yandex_path TEXT,
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_type TEXT,
    error_message TEXT,
    card_reported_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_holding_company_jobs_status_created
    ON holding_company_jobs (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_holding_company_jobs_unreported
    ON holding_company_jobs (finished_at, job_id)
    WHERE status = 'completed' AND card_reported_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_holding_company_jobs_tender_created
    ON holding_company_jobs (tender_id, created_at DESC);
