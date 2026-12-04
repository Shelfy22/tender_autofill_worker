import httpx
import pytest

from app.config import Settings
from app.services.ipro_file import IProFileUploader, normalize_ipro_object_id


def test_ipro_file_uploader_uploads_then_attaches_to_seldon_object(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    settings = Settings(
        postgres_dsn="postgresql://user:password@localhost/database",
        temp_root=tmp_path,
        ipro_file_base_url="https://ipro.example.test/api/ipro/file",
        ipro_file_session_id="test-session",
    )
    uploader = IProFileUploader(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))

    result = uploader.upload_and_attach(
        object_id="22955666",
        file_name="22955666.xlsx",
        content=b"xlsx-content",
    )

    assert result.object_id == "22955666"
    assert result.file_name == "22955666.xlsx"
    assert [request.url.path for request in requests] == [
        "/api/ipro/file/upload",
        "/api/ipro/file/ob_file/seldon",
    ]
    assert b'name="num"' in requests[0].content
    assert b"22955666" in requests[0].content
    assert b'name="rc"' in requests[0].content
    assert b"etp_document" in requests[0].content
    assert requests[1].headers["session-id"] == "test-session"
    assert dict(requests[1].url.params) == {
        "obj_id": "22955666",
        "obf_category": "aiFile",
        "obf_type": "import",
        "obf_file": "22955666.xlsx",
        "obf_dir": "etp_document",
    }


def test_ipro_file_object_id_must_be_safe() -> None:
    with pytest.raises(ValueError, match="Seldon object ID"):
        normalize_ipro_object_id("22955666; invalid")
