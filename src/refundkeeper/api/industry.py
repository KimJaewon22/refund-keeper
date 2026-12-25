"""업종 추정 API(/api/industry/guess). 올린 증빙을 이 PC에서 OCR·마스킹한 뒤 규칙으로 업종 후보와 근거 문구만 돌려준다.

모델·외부 전송 없음. 업종을 확정하지 않는다(사용자가 고른 뒤에야 분석 경로가 정해진다). 사건을 만들거나 업로드를 가져가지도 않는다.
"""
import hashlib
import tempfile
import time
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from refundkeeper.api.uploads import UploadError
from refundkeeper.extract.industry_guess import INDUSTRIES, guess_industry
from refundkeeper.extract.masking import MaskingReport
from refundkeeper.extract.ocr import EnsembleOcr, OcrUnavailable, get_default_ocr
from refundkeeper.extract.pipeline import ocr_and_mask_docs

MAX_PAGES = 20
CACHE_SECONDS = 300
_ocr_lock = Lock()                               # 동시에 OCR 한 건만(반복 호출로 PC 가 느려지지 않게)
_cache: dict[str, tuple[float, list[dict]]] = {}  # upload_id → (시각, 마스킹된 쪽 텍스트). 원본·이미지는 저장하지 않는다
router = APIRouter(prefix="/api/industry", tags=["industry"])


class GuessBody(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64)
    selected_industry: str | None = Field(default=None, max_length=20)


ONE_OCR = "보조 OCR이 없어 글자를 더 많이 확인해야 할 수 있어요. 설치 방법은 README의 '내 자료를 넣으려면'에 있어요."
NO_OCR = "이 PC에 문서를 읽는 OCR이 없어요. README의 '내 자료를 넣으려면'을 따라 설치해 주세요."


@router.get("/ocr")
def ocr_status() -> dict:
    """내 자료로 시작하기 화면에 보일 한 줄. 두 OCR로 대조할 수 있으면 빈 문자열."""
    try:
        engine = get_default_ocr()
    except OcrUnavailable:
        return {"notice": NO_OCR}
    return {"notice": "" if isinstance(engine, EnsembleOcr) else ONE_OCR}


@router.post("/guess")
def guess(body: GuessBody, request: Request) -> dict:
    service = request.app.state.demo
    if body.selected_industry and body.selected_industry not in INDUSTRIES:
        # 화면의 other 는 other_sports 로, 모르는 값은 비교하지 않는다.
        selected = {"other": "other_sports"}.get(body.selected_industry)
    else:
        selected = body.selected_industry or None
    try:
        docs = service.uploads.docs(body.upload_id)
    except UploadError as error:
        raise HTTPException(error.status, str(error)) from error
    if sum(len(d.pages) for d in docs) > MAX_PAGES:
        raise HTTPException(409, "올린 쪽수가 많아 업종을 미리 추정하지 못했어요. 업종을 직접 골라 주세요.")
    # 삭제 후 같은 문서 번호와 쪽수가 재사용될 수 있다.
    try:
        digest = hashlib.sha256()
        for doc in docs:
            digest.update(f"{doc.doc_id}:{doc.kind}:{len(doc.pages)}:".encode())
            for page in doc.pages:
                digest.update(hashlib.sha256(Path(page).read_bytes()).digest())
    except OSError as error:
        raise HTTPException(409, "증빙이 바뀌었어요. 다시 확인해 주세요.") from error
    signature = f"{body.upload_id}:{digest.hexdigest()}"
    with _ocr_lock:
        now = time.time()
        for key in [k for k, (at, _) in _cache.items() if now - at > CACHE_SECONDS]:
            del _cache[key]
        if signature not in _cache:
            try:
                with tempfile.TemporaryDirectory(prefix="rk_guess_") as work:
                    _raw, masked, _images = ocr_and_mask_docs(docs, get_default_ocr(), Path(work), MaskingReport())
            except Exception as error:   # OCR 엔진 부재·이미지 오류: 내부 문구는 보이지 않는다
                raise HTTPException(503, "문서를 읽는 OCR을 사용할 수 없어 업종을 미리 추정하지 못했어요. 업종을 직접 골라 주세요.") from error
            _cache[signature] = (now, [{"doc_id": p.doc_id, "page": p.page, "text": p.text} for p in masked])
        pages = _cache[signature][1]
    kinds = {d.doc_id: d.kind for d in docs}
    return guess_industry(pages, kinds, selected)
