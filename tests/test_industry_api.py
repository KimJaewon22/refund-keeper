"""업종 추정 API: 업로드를 가져가지 않고, 외부 호출 없이 후보·근거·충돌만 돌려준다. OCR 은 가짜 엔진으로 대체한다."""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from refundkeeper.api import industry
from refundkeeper.api.main import create_app
from refundkeeper.config import Settings
from refundkeeper.extract.ocr import OcrPage, OcrWord


class FakeOcr:
    name = "fake"
    LINES = {"academy": ["수강", "신청서", "교습비", "영수증"], "none": ["결제", "확인서", "금액"]}
    mode = "academy"

    def read(self, path, doc_id, page):
        words = [OcrWord(text=t, line=0, bbox=(10.0 + 60 * i, 10.0, 60.0 + 60 * i, 40.0)) for i, t in enumerate(self.LINES[self.mode])]
        return OcrPage(doc_id=doc_id, page=page, width=400, height=100, engine="fake", words=words)


@pytest.fixture
def client(tmp_path, monkeypatch):
    ocr = FakeOcr()
    monkeypatch.setattr(industry, "get_default_ocr", lambda: ocr)
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path.as_posix()}/app.db")
    with TestClient(create_app(tmp_path, settings)) as c:
        c.ocr = ocr
        yield c


def upload(client):
    upload_id = client.post("/demo/uploads").json()["upload_id"]
    buffer = BytesIO()
    Image.new("RGB", (900, 700), "white").save(buffer, "PNG")
    response = client.post(f"/demo/uploads/{upload_id}/pages?kind=contract", content=buffer.getvalue(),
                           headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 200, response.text
    return upload_id


def test_candidates_with_quotes_and_always_needs_confirmation(client):
    result = client.post("/api/industry/guess", json={"upload_id": upload(client)}).json()
    assert result["needs_user_confirmation"] is True and "confirmed" not in result
    assert result["candidates"][0]["industry"] == "academy" and result["candidates"][0]["matched"][0]["quote"]
    assert result["conflict"] is None


def test_conflict_with_selected_industry_and_other_alias(client):
    upload_id = upload(client)
    conflict = client.post("/api/industry/guess", json={"upload_id": upload_id, "selected_industry": "gym"}).json()
    assert conflict["conflict"] and conflict["conflict"]["selected_industry"] == "gym"
    assert client.post("/api/industry/guess", json={"upload_id": upload_id, "selected_industry": "academy"}).json()["conflict"] is None


def test_no_cues_means_no_candidates_and_follow_up(client):
    client.ocr.mode = "none"
    result = client.post("/api/industry/guess", json={"upload_id": upload(client)}).json()
    assert result["candidates"] == [] and result["follow_up_question"]


def test_guess_does_not_claim_the_upload_and_ocr_failure_is_friendly(client, monkeypatch):
    upload_id = upload(client)
    client.post("/api/industry/guess", json={"upload_id": upload_id})
    assert client.post("/api/industry/guess", json={"upload_id": upload_id}).status_code == 200   # 가져가지 않았으니 반복 가능
    monkeypatch.setattr(industry, "get_default_ocr", lambda: (_ for _ in ()).throw(RuntimeError("tesseract C:\\secret")))
    failed = client.post("/api/industry/guess", json={"upload_id": upload(client)})   # 캐시되지 않은 새 업로드
    assert failed.status_code == 503 and "secret" not in failed.text and "직접 골라" in failed.text
    assert client.post("/api/industry/guess", json={"upload_id": "nope"}).status_code == 404


def test_repeated_guess_reuses_cached_ocr(client, monkeypatch):
    calls = []
    real = client.ocr.read
    monkeypatch.setattr(client.ocr, "read", lambda *a: calls.append(1) or real(*a))
    upload_id = upload(client)
    for _ in range(3):
        assert client.post("/api/industry/guess", json={"upload_id": upload_id}).status_code == 200
    assert len(calls) == 1   # OCR 은 한 번만, 선택 업종이 달라도 캐시한 마스킹 텍스트로 다시 판단한다
    assert client.post("/api/industry/guess", json={"upload_id": upload_id, "selected_industry": "gym"}).json()["conflict"]
    assert len(calls) == 1


def test_replacing_same_length_document_discards_old_guess(client):
    upload_id = upload(client)
    endpoint = "/api/industry/guess"
    payload = {"upload_id": upload_id}
    first = client.post(endpoint, json=payload).json()
    assert first["candidates"][0]["industry"] == "academy"
    doc_id = first["candidates"][0]["matched"][0]["doc_id"]
    assert client.delete(f"/demo/uploads/{upload_id}/documents/{doc_id}").json()["deleted"]
    client.ocr.mode = "none"
    buffer = BytesIO()
    Image.new("RGB", (900, 700), "gray").save(buffer, "PNG")
    new = client.post(f"/demo/uploads/{upload_id}/pages?kind=contract", content=buffer.getvalue(),
                      headers={"Content-Type": "application/octet-stream"})
    assert new.status_code == 200
    assert client.post(endpoint, json=payload).json()["candidates"] == []


def test_ocr_status_tells_when_there_is_only_one_engine(monkeypatch):
    from refundkeeper.api import industry
    from refundkeeper.extract.ocr import EnsembleOcr, OcrUnavailable

    class One:
        name = "one"

    def missing():
        raise OcrUnavailable("none")

    monkeypatch.setattr(industry, "get_default_ocr", One)
    assert industry.ocr_status() == {"notice": industry.ONE_OCR}
    monkeypatch.setattr(industry, "get_default_ocr", lambda: EnsembleOcr(One(), One()))
    assert industry.ocr_status() == {"notice": ""}
    monkeypatch.setattr(industry, "get_default_ocr", missing)
    assert industry.ocr_status() == {"notice": industry.NO_OCR}
