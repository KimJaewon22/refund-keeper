"""학원·교습소 제한 범위 API. settings.hagwon_enabled 가 켜진 경우에만 api/main.py 가 이 라우터를 등록한다(꺼지면 경로 자체가 없다).

헬스장 업로드·그래프 경로와 섞지 않는다. 이 API 는 '이미 추출된 항목 + 마스킹 OCR 줄'을 받아 코드가 검증·계산한다(모델 호출 없음).
금액 등 Decimal 은 문자열로 돌려준다.
"""
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from refundkeeper.config import Settings
from refundkeeper.extract.hagwon_prompts import build_request
from refundkeeper.extract.ocr import OcrPage, OcrWord
from refundkeeper.extract.prompts import PageText
from refundkeeper.extract.vlm import RawItem
from refundkeeper.hagwon.service import DISCLAIMER, SCOPE_NOTICE, HagwonDisabled, analyze_hagwon_case
from refundkeeper.schemas.hagwon import HagwonProvider, HagwonReason, LessonMode


class PageLines(BaseModel):
    doc_id: str
    page: int = Field(ge=1)
    lines: list[str] = Field(max_length=200)   # 마스킹된 OCR 줄


class UserStatements(BaseModel):
    provider_type: HagwonProvider | None = None
    lesson_mode: LessonMode | None = None
    return_reason: HagwonReason | None = None
    period_within_one_month: bool | None = None


class AnalyzeBody(BaseModel):
    user: UserStatements = Field(default_factory=UserStatements)
    kinds: dict[str, str]                       # doc_id → 문서 종류(contract|receipt|termination_notice|...|other)
    items: list[RawItem] = Field(max_length=200)
    pages: list[PageLines] = Field(max_length=50)
    user_values: dict[str, str] = Field(default_factory=dict)
    resolutions: dict[str, dict] = Field(default_factory=dict)


class PromptBody(BaseModel):
    kinds: dict[str, str]
    pages: list[PageLines] = Field(max_length=50)


def _ocr_page(p: PageLines) -> OcrPage:
    words = []
    for index, line in enumerate(p.lines):
        x = 10.0
        for token in line.split():
            words.append(OcrWord(text=token, line=index, bbox=(x, 10.0 + 40 * index, x + 10 * len(token), 30.0 + 40 * index)))
            x += 10 * len(token) + 10
    return OcrPage(doc_id=p.doc_id, page=p.page, width=1000, height=max(2000, 40 * len(p.lines) + 40), engine="api", words=words)


def make_hagwon_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api/hagwon", tags=["hagwon"])

    @router.get("/config")
    def config() -> dict:
        return {"enabled": settings.hagwon_enabled, "scope_notice": SCOPE_NOTICE, "disclaimer": DISCLAIMER}

    @router.post("/analyze")
    def analyze(body: AnalyzeBody) -> dict:
        try:
            report = analyze_hagwon_case(settings, body.user.model_dump(mode="json", exclude_none=True), body.kinds,
                                         body.items, [_ocr_page(p) for p in body.pages], body.user_values, body.resolutions)
        except HagwonDisabled as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        return {
            "decision": report.decision, "hold_reasons": report.hold_reasons, "missing": report.missing,
            "messages": report.messages, "questions": report.questions, "conflicts": report.conflicts,
            "rejected": [list(r) for r in report.rejected], "checklist": report.checklist, "draft": report.draft,
            "notices": report.notices, "value_conflicts": report.value_conflicts, "evidence_disagreements": report.evidence_disagreements, "sources": report.sources,
            "reconcile_log": report.reconcile_log,
            "reference_amounts": {k: str(v) for k, v in report.reference_amounts.items() if isinstance(v, Decimal)},
            "result": report.result.model_dump(mode="json") if report.result else None,
        }

    @router.post("/prompt-request")
    def prompt_request(body: PromptBody) -> dict:
        pages = [PageText(doc_id=p.doc_id, kind=body.kinds.get(p.doc_id, "other"), page=p.page,
                          filename=f"{p.doc_id}_p{p.page}.png", text="\n".join(p.lines)) for p in body.pages]
        return {"request": build_request(pages)}

    from refundkeeper.api.hagwon_web import make_web_router   # 화면용 사건 흐름(마스킹 승인 게이트는 서버가 쥔다)
    router.include_router(make_web_router(settings))
    return router
