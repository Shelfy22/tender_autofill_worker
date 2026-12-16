# Holding Companies

Separate processor for closed tenders received from a holding-company mailbox.
It does not call Seldon and does not download attachments: n8n sends the e-mail
text and text already extracted from the single attachment.

## Processing flow

1. n8n sends POST /jobs with a stable idempotencyKey (mailbox Message-ID or UID).
   The API saves the input and state in PostgreSQL table holding_company_jobs,
   then creates a task in the separate holding-companies queue.
2. A worker runs one structured LLM call which extracts fields and products together.
3. Product positions go through the existing ETM/Qdrant product matching flow.
4. The worker saves result JSON, warnings and the Yandex Disk path of the
   separate Excel product-matching report in PostgreSQL.
5. n8n polls GET /jobs/{jobId}; once completed, it gets JSON from
   GET /jobs/{jobId}/result and forms the common holding-company file. The
   product-matching Excel is already uploaded by the worker to Yandex Disk.

The report contains the employee-facing product columns: tender product,
selected ETM product, code/link, manufacturer, quantity, unit, price, amount,
the selected ETM-product characteristics, rationale and manual-review columns.
It deliberately does not contain source characteristics or a characteristic
comparison: holding-company materials usually do not contain a technical
specification sufficient for such matching.

There is deliberately no second LLM consolidation of fields. The e-mail and
the one attachment form one linked source unit. Code builds the final JSON after
product matching so coverage and estimated price use actual catalog results.

The old shared filesystem is no longer on the processing path. Duplicate
delivery of the same mailbox message returns the existing job instead of
starting an additional LLM run. If that existing job is `failed`, repeating
the same POST atomically requeues it for one more attempt.

## n8n input

~~~
{
  "tenderId": "2000526719",
  "idempotencyKey": "mailbox:<Message-ID>",
  "emailText": "Full e-mail text",
  "attachmentName": "BID2000526719.PDF",
  "attachmentText": "Text extracted by n8n from the attachment",
  "receivedAt": "2026-11-14T12:16:00+03:00"
}
~~~

tenderId and emailText are required. attachmentText may be empty for a message
without an attachment. If idempotencyKey is absent, the API derives a SHA-256
key from the request; passing the mailbox key is preferred.

## Output fields

fields in /result contains:

- proposalStartDate;
- proposalEndDate;
- holdingCompany;
- supplyConditions;
- sourceUrl;
- paymentDelay;
- tenderStatus;
- tenderStatusReason;
- tenderStatusNote;
- deliveryNote.

productCheck contains coverage, matched-position counts and estimated catalog
price indicators.

GET /jobs/{jobId} returns only safe state: status, attempt, timestamps,
warnings, error type and the reportFileName/reportYandexPath after completion.
It never exposes the private e-mail or attachment text. GET /jobs/{jobId}/report
now returns this report metadata, not the binary file.

## n8n common-file query

n8n should create the common holding-company card/report from completed rows in
PostgreSQL. The product workbook does not pass through n8n.

~~~sql
SELECT
    job_id,
    tender_id,
    result_json -> 'fields' ->> 'proposalStartDate' AS proposal_start_date,
    result_json -> 'fields' ->> 'proposalEndDate' AS proposal_end_date,
    result_json -> 'fields' ->> 'holdingCompany' AS holding_company,
    result_json -> 'fields' ->> 'supplyConditions' AS supply_conditions,
    result_json -> 'fields' ->> 'sourceUrl' AS source_url,
    result_json -> 'fields' ->> 'paymentDelay' AS payment_delay,
    result_json -> 'fields' ->> 'tenderStatus' AS tender_status,
    result_json -> 'fields' ->> 'tenderStatusReason' AS tender_status_reason,
    result_json -> 'fields' ->> 'tenderStatusNote' AS tender_status_note,
    result_json -> 'fields' ->> 'deliveryNote' AS delivery_note,
    report_yandex_path
FROM holding_company_jobs
WHERE status = 'completed' AND card_reported_at IS NULL
ORDER BY finished_at, job_id;
~~~

After a successful common-file upload, mark only those rows as sent:

~~~sql
UPDATE holding_company_jobs
SET card_reported_at = NOW(), updated_at = NOW()
WHERE job_id = ANY($1::text[]) AND status = 'completed';
~~~

## Status reasons

The approved holding-company directory is in policy.py. The LLM may select
only one of these reasons and must provide a direct quote in the status note.
Two rules are deterministic: delivery deadline means more than 18 months from
the received e-mail date, and the indivisible-lot reason means an explicitly
indivisible lot with catalog coverage below 80%. An unknown reason can never
turn a tender into a rejection.

## Launch

~~~
docker compose --profile holding-companies up -d --build holding-companies-api holding-companies-worker
~~~

The container uses the same PostgreSQL, LLM, catalog and Yandex Disk token as
the main service.
Additional variables:

~~~
HOLDING_COMPANIES_API_PORT=8010
HOLDING_COMPANIES_CELERY_QUEUE=holding-companies
HOLDING_COMPANIES_SOFT_TIME_LIMIT_SECONDS=1800
HOLDING_COMPANIES_HARD_TIME_LIMIT_SECONDS=1920
HOLDING_COMPANIES_YANDEX_DISK_AUTOPODBOR_PATH=ХК
~~~
