from holding_companies.models import HoldingTenderInput
from holding_companies.repository import HoldingJobRepository


def test_holding_idempotency_key_prefers_mailbox_key() -> None:
    payload = HoldingTenderInput(
        tenderId="2000526719",
        emailText="mail body",
        idempotencyKey=" mailbox:<abc@example.test> ",
    )

    assert HoldingJobRepository.idempotency_key(payload) == "mailbox:<abc@example.test>"


def test_holding_idempotency_key_is_stable_for_same_request() -> None:
    first = HoldingTenderInput(
        tenderId="2000526719",
        emailText="mail body",
        attachmentName="BID.pdf",
        attachmentText="attachment",
    )
    same_content = HoldingTenderInput(
        tenderId="2000526719",
        emailText="mail body",
        attachmentName="BID.pdf",
        attachmentText="attachment",
    )
    changed_content = HoldingTenderInput(
        tenderId="2000526719",
        emailText="mail body changed",
        attachmentName="BID.pdf",
        attachmentText="attachment",
    )

    assert HoldingJobRepository.idempotency_key(first) == HoldingJobRepository.idempotency_key(same_content)
    assert HoldingJobRepository.idempotency_key(first) != HoldingJobRepository.idempotency_key(changed_content)


def test_holding_public_state_excludes_private_input() -> None:
    state = {
        "job_id": "job-1",
        "tender_id": "2000526719",
        "status": "completed",
        "attempt": 1,
        "input_json": {"emailText": "private", "attachmentText": "private"},
        "report_file_name": "2000526719.xlsx",
        "report_yandex_path": "disk:/Тендеры автоподбор/2000526719.xlsx",
        "warnings": [],
    }

    public = HoldingJobRepository.public_state(state)

    assert public["jobId"] == "job-1"
    assert public["reportYandexPath"] == "disk:/Тендеры автоподбор/2000526719.xlsx"
    assert "input_json" not in public
    assert "emailText" not in public
