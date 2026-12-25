"""승인된 페이지를 로컬 Ollama 서버에서 읽는 VLM 어댑터."""
from base64 import b64encode
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image
from pydantic import ValidationError

from refundkeeper.assistant.model import require_loopback
from refundkeeper.extract.prompts import (
    extraction_instructions,
    extraction_schema,
    page_message,
    region_scope,
)
from refundkeeper.extract.vlm import OLLAMA_MODELS, RawExtraction


class OllamaUnavailable(RuntimeError):
    pass


class OllamaVlm:
    def __init__(self, url: str, model: str):
        require_loopback(url)
        if model not in OLLAMA_MODELS:
            raise ValueError("지원하는 로컬 비전 모델을 선택하세요.")
        self.url = f"{url.rstrip('/')}/api/chat"
        self.name = model

    def read_page(self, *, doc_id: str, kind: str, page: int, image: Path, ocr: str) -> RawExtraction:
        try:
            image_bytes = image.read_bytes()
        except OSError as exc:
            raise OllamaUnavailable("마스킹 이미지를 읽을 수 없습니다.") from exc
        return self._extract(doc_id, kind, page, image_bytes, ocr)

    def read_region(self, *, doc_id: str, kind: str, page: int, image: Path,
                    bbox: tuple[int, int, int, int], ocr: str, field: str) -> RawExtraction:
        buffer = BytesIO()
        try:
            with Image.open(image) as masked:
                masked.crop(bbox).save(buffer, format="PNG")
        except OSError as exc:
            raise OllamaUnavailable("마스킹 이미지의 지정 영역을 읽을 수 없습니다.") from exc
        return self._extract(doc_id, kind, page, buffer.getvalue(), ocr, field=field)

    def _extract(self, doc_id: str, kind: str, page: int, image: bytes, ocr: str, *,
                 field: str | None = None) -> RawExtraction:
        instructions = extraction_instructions({doc_id: kind})
        if field:
            instructions += "\n" + region_scope(field)
        try:
            response = httpx.post(
                self.url, timeout=httpx.Timeout(45 if field else 120, connect=3), trust_env=False,
                json={"model": self.name, "stream": False, "format": extraction_schema(),
                      "options": {"temperature": 0},
                      "messages": [
                          {"role": "system", "content": instructions},
                          {"role": "user", "content": page_message(doc_id, kind, page, ocr),
                           "images": [b64encode(image).decode("ascii")]},
                      ]},
            )
            response.raise_for_status()
            output = RawExtraction.model_validate_json(response.json()["message"]["content"])
            if "items" not in output.model_fields_set:
                raise ValueError("items 배열 누락")
        except httpx.ConnectError as exc:
            raise OllamaUnavailable("로컬 Ollama에 연결할 수 없습니다. Ollama를 실행한 뒤 다시 시도하세요.") from exc
        except httpx.TimeoutException as exc:
            raise OllamaUnavailable("로컬 모델의 응답 시간이 초과되었습니다. 모델 상태를 확인한 뒤 다시 시도하세요.") from exc
        except httpx.HTTPStatusError as exc:
            message = (f"Ollama에 {self.name} 모델이 없습니다. ollama pull {self.name} 후 다시 시도하세요."
                       if exc.response.status_code == 404 else "로컬 Ollama가 추출 요청을 처리하지 못했습니다.")
            raise OllamaUnavailable(message) from exc
        except (ValidationError, ValueError, KeyError, TypeError, OSError, httpx.HTTPError) as exc:
            raise OllamaUnavailable("로컬 모델의 구조화 응답 또는 마스킹 이미지를 읽을 수 없습니다.") from exc
        items = [item for item in output.items if (item.doc_id, item.page) == (doc_id, page)
                 and (field is None or item.field == field)]
        return RawExtraction(items=items, model=self.name)
