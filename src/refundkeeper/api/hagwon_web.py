"""학원 화면용 사건 API(/api/hagwon/cases). settings.hagwon_enabled 일 때만 api/hagwon.py 가 등록한다.

브라우저는 OCR 줄이나 추출 항목을 보내지 않는다. 마스킹 승인(지문)·추출·계산은 모두 서버가 맡는다.
"""
from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from refundkeeper import runlog
from refundkeeper.assistant.models import FollowupRequest, FollowupResponse
from refundkeeper.config import Settings
from refundkeeper.hagwon.demo_cases import SCENARIOS
from refundkeeper.hagwon.web import ANSWER_FIELDS, HagwonWebService, WebError
from refundkeeper.schemas.hagwon import HagwonProvider, HagwonReason


class UserStatements(BaseModel):
    provider_type: HagwonProvider | None = None
    return_reason: HagwonReason | None = None
    period_within_one_month: bool | None = None


class StartBody(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64)
    user: UserStatements = Field(default_factory=UserStatements)


class DemoStartBody(BaseModel):
    scenario: str = Field(max_length=40)


class ApproveBody(BaseModel):
    fingerprints: dict[str, str] = Field(max_length=20)
    mode: str = Field(default="cli_auto", pattern="^(demo|cli_auto)$")


class AnswerBody(BaseModel):
    values: dict[str, str] = Field(default_factory=dict, max_length=len(ANSWER_FIELDS))
    resolutions: dict[str, str] = Field(default_factory=dict, max_length=len(ANSWER_FIELDS))   # 필드 → evidence | user
    seller_amount: int | None = Field(default=None, ge=0, le=1_000_000_000)


class ManualMaskBody(BaseModel):
    doc_id: str = Field(min_length=1, max_length=100)
    page: int = Field(ge=1, le=100)
    bbox: list[float] = Field(min_length=4, max_length=4)   # 가려진 이미지의 픽셀 좌표 x0, y0, x1, y1


class EvidenceBody(BaseModel):
    upload_id: str | None = Field(default=None, max_length=64)
    demo: bool = False


def make_web_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/cases", tags=["hagwon-web"])   # 상위 라우터(/api/hagwon)에 붙는다

    def service(request: Request) -> HagwonWebService:
        state = request.app.state
        if getattr(state, "hagwon_web", None) is None:
            demo = state.demo
            state.hagwon_web = HagwonWebService(demo.directory, demo.uploads, demo.cli, settings)
        return state.hagwon_web

    def guard(call):
        try:
            return call()
        except WebError as error:
            raise HTTPException(error.status, error.message) from error
        except ValueError as error:   # 잘못된 UUID 등
            raise HTTPException(404, "사건을 찾을 수 없어요.") from error

    def logged(request: Request, call) -> dict:
        """처리 요청의 단계 기록. 금액, 증빙 본문, 이름은 쓰지 않는다."""
        started = perf_counter()
        view = guard(call)
        report = view.get("report")
        if view["status"] == "masking_review":   # 아직 모델이 읽지 않았다
            steps = [{"name": "가리기 승인 대기", "actor": "user", "status": "needs_user"}]
        else:
            steps = [{"name": "증빙 읽기", "actor": "code" if view["scenario"] != "upload" else "model",
                      "status": "found" if report else "needs_user"}]
        if report:
            steps.append({"name": "환급액 계산", "actor": "code",
                          "status": "found" if report["amount"] is not None else "insufficient",
                          "evidence_ids": ["hagwon_decree_annex4"]})
        runlog.append(request.app.state.demo.directory / runlog.FILE_NAME, {
            "kind": "case", "industry": "academy", "status": view["status"],
            "hold_reasons": sorted([*(q["field"] for q in report["questions"]), *report["conflicts"]]) if report else [],
            "elapsed_ms": round((perf_counter() - started) * 1000), "steps": steps})
        return view

    @router.get("/demo-scenarios")
    def demo_scenarios() -> list[dict]:
        return [{"key": s.key, "title": s.title, "summary": s.summary} for s in SCENARIOS.values()]

    @router.post("")
    def start(body: StartBody, request: Request) -> dict:
        return guard(lambda: service(request).start_upload(body.upload_id, body.user.model_dump(mode="json", exclude_none=True)))

    @router.post("/demo")
    def start_demo(body: DemoStartBody, request: Request) -> dict:
        return guard(lambda: service(request).start_demo(body.scenario))

    @router.get("/{case_id}")
    def get_case(case_id: UUID, request: Request, version: int | None = None) -> dict:
        return guard(lambda: service(request).view(case_id, version))

    @router.post("/{case_id}/approve")
    def approve(case_id: UUID, body: ApproveBody, request: Request) -> dict:
        from refundkeeper.api.demo import has_model_consent
        return logged(request, lambda: service(request).approve(case_id, body.fingerprints, body.mode, has_model_consent(request)))

    @router.get("/{case_id}/page/{doc_id}/{page}")
    def page_image(case_id: UUID, doc_id: str, page: int, request: Request) -> Response:
        data = guard(lambda: service(request).page_image(case_id, doc_id, page))
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "no-store"})

    @router.post("/{case_id}/manual-mask")
    def manual_mask(case_id: UUID, body: ManualMaskBody, request: Request) -> dict:
        return guard(lambda: service(request).add_manual_mask(case_id, body.doc_id, body.page, body.bbox))

    @router.post("/{case_id}/answer")
    def answer(case_id: UUID, body: AnswerBody, request: Request) -> dict:
        return logged(request, lambda: service(request).answer(case_id, body.values, body.seller_amount, body.resolutions))

    @router.post("/{case_id}/follow-up", response_model=FollowupResponse)
    def follow_up(case_id: UUID, body: FollowupRequest, request: Request) -> FollowupResponse:
        """법령 근거 질문. 사건의 금액과 저장 상태는 바꾸지 않고 질문도 저장하지 않는다."""
        from refundkeeper.api.demo import has_model_consent
        case = guard(lambda: service(request).view(case_id))
        if not case.get("report"):
            return FollowupResponse(message="증빙의 가림 확인과 계산을 마친 뒤 질문할 수 있습니다.")
        return request.app.state.demo.supervisor.ask_law(
            body.question, industry="academy", model_consent=has_model_consent(request))

    @router.post("/{case_id}/evidence")
    def evidence(case_id: UUID, body: EvidenceBody, request: Request) -> dict:
        def run():
            if body.demo:
                return service(request).add_demo_evidence(case_id)
            if not body.upload_id:
                raise WebError(422, "보완할 증빙 업로드가 필요해요.")
            return service(request).add_evidence(case_id, body.upload_id)
        return logged(request, run)

    @router.delete("/{case_id}")
    def delete(case_id: UUID, request: Request) -> dict[str, bool]:
        return {"deleted": guard(lambda: service(request).delete(case_id))}

    return router
