from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from app.config import Settings


_OBJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@dataclass(frozen=True)
class IProFileUpload:
    object_id: str
    file_name: str


def normalize_ipro_object_id(value: object) -> str:
    """Validate the Seldon object identifier accepted by the iPRO file API."""

    object_id = str(value or "").strip()
    if not _OBJECT_ID_PATTERN.fullmatch(object_id):
        raise ValueError("iPRO Seldon object ID must contain only letters, digits, '_' or '-'")
    return object_id


class IProFileUploader:
    """Upload an XLSX and bind it to the corresponding Seldon object in iPRO."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        session_id = settings.ipro_file_session_id
        if session_id is None or not session_id.get_secret_value().strip():
            raise ValueError("IPRO_FILE_SESSION_ID is not configured")

        self.base_url = settings.ipro_file_base_url.rstrip("/")
        self.session_id = session_id.get_secret_value()
        self._owns_client = client is None
        self.client = client or httpx.Client(
            timeout=settings.ipro_file_timeout_seconds,
            verify=settings.ipro_file_verify_ssl,
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def upload_and_attach(
        self,
        *,
        object_id: object,
        file_name: str,
        content: bytes,
    ) -> IProFileUpload:
        normalized_id = normalize_ipro_object_id(object_id)
        expected_file_name = f"{normalized_id}.xlsx"
        if file_name != expected_file_name:
            raise ValueError("iPRO report filename must be '<Seldon ID>.xlsx'")

        upload = self.client.post(
            f"{self.base_url}/upload",
            data={"num": normalized_id, "rc": "etp_document", "resize": "146"},
            files={"fileToUpload": (file_name, content, _XLSX_MEDIA_TYPE)},
        )
        upload.raise_for_status()

        attachment = self.client.post(
            f"{self.base_url}/ob_file/seldon",
            params={
                "obj_id": normalized_id,
                "obf_category": "aiFile",
                "obf_type": "import",
                "obf_file": file_name,
                "obf_dir": "etp_document",
            },
            headers={"session-id": self.session_id},
        )
        attachment.raise_for_status()
        return IProFileUpload(object_id=normalized_id, file_name=file_name)


def upload_product_matching_report_to_ipro(
    settings: Settings,
    *,
    object_id: object,
    filename: str,
    content: bytes,
) -> IProFileUpload:
    uploader = IProFileUploader(settings)
    try:
        return uploader.upload_and_attach(
            object_id=object_id,
            file_name=filename,
            content=content,
        )
    finally:
        uploader.close()
