"""로컬 가상 사건 API. 실행 체크포인트와 앱 DB 이력을 분리해 보관한다."""
from base64 import b64encode
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
import shutil
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image
from fastapi import APIRouter, HTTPException, Request, Response
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, Field, ValidationError, computed_field, field_validator

from demo.adapters import SCENARIOS, DemoEvidence
from demo.synth_evidence import FontNotFound
from refundkeeper import runlog
from refundkeeper.assistant.models import FollowupRequest, FollowupResponse
from refundkeeper.assistant.subscription_cli import CliFailure, SubscriptionCli
from refundkeeper.assistant.supervisor import Supervisor
from refundkeeper.chat.extract import extract_chat_candidates, mask_text, subscription_model_fn
from refundkeeper.chat.session import (MAX_CHAT_CHARS, ChatConfirmError, ChatEntry, ChatSession, build_session,
                                        confirm_candidate, masked_fingerprint)
from refundkeeper.api.uploads import MAX_FILE_BYTES, UploadError, UploadStore
from refundkeeper.config import Settings
from refundkeeper.extract.clause_semantic import build_prompt, verified_claims
from refundkeeper.extract.legibility import is_unreadable, unreadable_message
from refundkeeper.disclosure import (AI_NOTICE, CLI_NOTICE, DRAFT_NOTICE, EXTRACTION_NOTICES, FOLLOWUP_NOTICE,
                                     UPLOAD_EXTRACTION_NOTICES)
from refundkeeper.extract.masking import MASK_TOKEN, ManualMaskRegion
from refundkeeper.extract.ocr import OcrEngine, OcrPage, get_default_ocr
from refundkeeper.extract.prompts import PageText, build_request, extraction_instructions
from refundkeeper.extract.quotes import locate_quote
from refundkeeper.extract.repair import ExtractionHandoff
from refundkeeper.extract.vlm import (CLI_LABELS, ExtractionChoice, RawExtraction, UnconfiguredVlm,
                                      cli_model_label)
from refundkeeper.graph.build import build_graph
from refundkeeper.graph.nodes import Deps, _fingerprints
from refundkeeper.graph.runner import CaseRunner, RunOutcome
from refundkeeper.graph.state import Issue, Snapshot, UserReply
from refundkeeper.money import won
from refundkeeper.rules.applicability import SPECIAL_CONDITIONS, Industry, ReturnReason
from refundkeeper.evidence.checklist import Checklist, snapshot_checklist
from refundkeeper.evidence.log import EvidenceLogEntry, chronological
from refundkeeper.persistence import CaseStore
from refundkeeper.rules.ics import timeline_to_ics
from refundkeeper.rules.timeline import Timeline, build_timeline
from refundkeeper.schemas.draft import DRAFT_LABELS

Scenario = Literal["vendor", "vendor_explicit", "contract", "pt", "upload"]
router = APIRouter(prefix="/demo/cases")
CONSENT_HEADER = "x-model-consent"


def has_model_consent(request: Request) -> bool:
    """화면의 모델 사용 동의 체크박스가 켜진 요청인지. 동의 없이는 외부 모델(구독 CLI)을 부르지 않는다."""
    return request.headers.get(CONSENT_HEADER) == "1"


def web_options() -> dict:
    return {
        "notice": AI_NOTICE,
        "extraction_notices": EXTRACTION_NOTICES,
        "upload_extraction_notices": UPLOAD_EXTRACTION_NOTICES,
        "followup_notice": FOLLOWUP_NOTICE,
        "cli_notice": CLI_NOTICE,
        "draft_notice": DRAFT_NOTICE,
        "cli_labels": CLI_LABELS,
        "draft_labels": DRAFT_LABELS,
    }


class ReviewPage(BaseModel):
    page: int
    text: str
    image_base64: str


class MaskReview(BaseModel):
    doc_id: str
    kind: str
    fingerprint: str
    pages: list[ReviewPage]
    manual_count: int = 0     # 사용자가 직접 지정한 마스킹 영역 수
    unreadable_pages: list[int] = Field(default_factory=list)   # OCR 이 글자를 거의 읽지 못한 쪽(재촬영 안내 대상)
    unreadable_notice: str = ""


class WebSnapshot(Snapshot):
    @computed_field
    @property
    def variant_amounts(self) -> dict[str, dict[str, str]]:
        """기준별 금액의 표시 문자열. 원 미만 처리를 서버에서 적용한다."""
        return {"date_basis": {key: won(value) for key, value in self.result.date_basis_variants.items()},
                "policy": {key: won(value) for key, value in self.result.policy_variants.items()}}

    @computed_field
    @property
    def seller_gap(self) -> Decimal | None:
        """화면에 표시하는 계산값과 사업자 안내액의 차이."""
        amount = self.result.amount_rounded
        seller = self.seller_formula
        if self.result.status == "OK" and amount is not None and seller and seller.amount is not None:
            return amount - seller.amount
        return None

    @computed_field
    @property
    def timeline(self) -> Timeline:
        """환급 일정·기한 타임라인(코드 계산). 미결 가정은 항목마다 포함한다."""
        return snapshot_timeline(self)

    @computed_field
    @property
    def checklist(self) -> Checklist:
        """증빙 체크리스트(코드 규칙). 대체 증빙은 안내일 뿐 효력 판단이 아니다."""
        return snapshot_checklist(self)

    @computed_field
    @property
    def evidence_history(self) -> list[EvidenceLogEntry]:
        """증빙 추가·교체 이력(시간순)."""
        return chronological(self.evidence_log)


def snapshot_timeline(snapshot: Snapshot) -> Timeline:
    return build_timeline(snapshot.deadlines, certified_mail=snapshot.user_facts.want_certified_mail,
                          consultation_guided=bool(snapshot.user_facts.consultation_guided))


class FactQuestion(BaseModel):
    """적용 요건을 판단하려면 사용자가 알려 줘야 하는 사실. 코드가 정한 사유 코드와 안내 문장만 담는다."""
    code: str
    message: str
    unblock: str = ""


class ContractPages(BaseModel):
    """계약 문서 하나의 쪽수 현황. 사용자가 문서별 전체 쪽수를 입력할 수 있게 화면에 보여 준다."""
    doc_id: str
    reviewed_pages: list[int]
    ocr_total_pages: int | None = None   # 문서의 쪽 표기에서 읽은 전체 쪽수(없으면 None)


class DemoCase(BaseModel):
    case_id: UUID
    scenario: Scenario
    status: Literal["interrupted", "completed"]
    can_add_evidence: bool = False
    extraction: ExtractionChoice = Field(default_factory=ExtractionChoice)
    agent_engines: dict[str, str] = Field(default_factory=dict)
    cli_docs: list[MaskReview] = Field(default_factory=list)
    cli_instructions: str = ""
    cli_fallbacks: dict[str, str] = Field(default_factory=dict)
    extraction_error: str = ""
    fact_questions: list[FactQuestion] = Field(default_factory=list)
    contract_pages: list[ContractPages] = Field(default_factory=list)   # 적용 요건 질문 중 계약 문서별 쪽수 현황
    extraction_handoffs: list[ExtractionHandoff] = Field(default_factory=list)
    masking: list[MaskReview] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    versions: list[int]
    snapshot: WebSnapshot | None = None


MAX_MANUAL_REGIONS = 50   # 문서당 직접 지정 영역 상한(과도한 입력 방지)


class ManualMaskInput(BaseModel):
    """마스킹 확인 화면에서 사용자가 이미지 위에 직접 그린 영역(마스킹본 이미지의 픽셀 좌표). 메모는 받지 않는다."""
    doc_id: str = Field(max_length=100)
    page: int = Field(ge=1, le=1000)
    bbox: tuple[float, float, float, float]


class DemoAction(BaseModel):
    action: Literal["approve_masking", "add_receipt", "hold", "import_cli", "retry_extraction", "set_options",
                    "use_manual_cli", "add_manual_mask", "clear_manual_masks", "answer_facts", "answer_field", "answer_special_condition"]
    condition_field: Literal["receipt_includes_deposit", "membership_paused", "membership_transferred",
                             "prior_refund_received", "bundled_with_other_service"] | None = None
    condition_present: bool | None = None
    # answer_facts: 사용자가 직접 확인해 알려 주는 사실(증빙으로 확인된 값이 아니다)
    confirmed_no_refund_clause: bool | None = None   # 계약서·약관 전체에서 반환 조항이 없음을 확인했다
    confirmed_refund_clause: bool = False
    declared_total_pages: int | None = Field(default=None, ge=1, le=200)   # 계약서·약관 전체 쪽수(쪽 표기가 없는 문서용 사용자 진술)
    # answer_facts: 계약 문서별 전체 쪽수(문서가 여러 개일 때). 키는 문서 id.
    declared_pages_by_doc: dict[str, int] = Field(default_factory=dict, max_length=20)
    contract_start: date | None = None
    independently_confirmed_start: bool = False
    payment_timing_confirmation: Literal["postpaid", "repaid", "delayed_approval", "other", "unknown"] | None = None
    confirmed_payment_date: date | None = None
    contract_end: date | None = None
    # answer_field: 결제액이 비었거나 충돌할 때 사용자가 직접 입력한 값(원). 증빙이 아니라 진술이므로 결과는 가정 입력으로 표시된다.
    paid_amount: int | None = Field(default=None, ge=1, le=1_000_000_000)
    confirm_paid_excludes_deposit: bool = False
    # answer_field: 계약서에 총 이용일수·횟수가 적혀 있지 않아 기간 유형을 알 수 없을 때(choose_period_type) 사용자가 계약서를 보고 알려 주는 값.
    # 둘 중 하나만 보낸다. 증빙이 아니라 진술이므로 결과는 가정 입력으로 표시된다. 시작일~종료일에서 일수를 대신 계산하지 않는다.
    contract_days: int | None = Field(default=None, ge=1, le=3650)
    contract_sessions: int | None = Field(default=None, ge=1, le=1000)
    # answer_field: 해지가 사업자에게 도달한 시각을 사용자가 직접 입력(증빙 없음 → 사용자 진술, 결과는 가정 입력으로 표시된다)
    termination_arrived_at: datetime | None = None
    termination_requested_at: datetime | None = None
    manual_masks: list[ManualMaskInput] = Field(default_factory=list, max_length=MAX_MANUAL_REGIONS)   # add_manual_mask(한 번에 여러 개)
    doc_id: str | None = Field(default=None, max_length=100)   # clear_manual_masks
    consultation_guided: bool | None = None   # set_options: 상담에서 피해구제 신청 안내를 받았는가
    # set_options: 이 도구가 계산하지 않는 계약 조건(사용자 진술). True 로 알리면 금액 대신 보류한다.
    receipt_includes_deposit: bool | None = None
    membership_paused: bool | None = None
    membership_transferred: bool | None = None
    prior_refund_received: bool | None = None
    bundled_with_other_service: bool | None = None
    want_certified_mail: bool | None = None   # set_options: 내용증명 문안도 받기
    fingerprints: dict[str, str] = Field(default_factory=dict)
    cli_output: str | None = Field(default=None, max_length=100_000)
    cli_review_output: str | None = Field(default=None, max_length=100_000)
    cli_fallback: Literal["primary", "review"] | None = None


def manual_regions_after_add(review: dict, items: list[ManualMaskInput], existing: list[ManualMaskRegion]) -> list[ManualMaskRegion]:
    """새 수동 영역들을 검증하고, 영역이 걸린 문서별로 기존 영역과 합친 전체 목록을 돌려준다(그래프는 문서별로 통째로 바꾼다).
    영역은 마스킹 확인 중인 문서·쪽의 이미지 안에 있어야 한다. 승인 지문은 보내지 않으므로 항상 다시 확인해야 한다.
    여러 영역을 한 번에 받는 이유: 한 번 보낼 때마다 마스킹 재확인 횟수(max_masking_prompts)를 쓰기 때문이다."""
    if not items:
        raise HTTPException(422, "마스킹할 영역이 필요합니다.")
    docs = {d["doc_id"]: d for d in review["docs"]}
    sizes: dict[tuple[str, int], tuple[int, int]] = {}
    added: list[ManualMaskRegion] = []
    for item in items:
        doc = docs.get(item.doc_id)
        if doc is None:
            raise HTTPException(404, "마스킹 확인 중인 문서가 아닙니다.")
        pages = {page["page"]: path for page, path in zip(doc["masked_pages"], doc["masked_images"], strict=True)}
        if item.page not in pages:
            raise HTTPException(404, "문서에 없는 쪽입니다.")
        if (item.doc_id, item.page) not in sizes:
            with Image.open(pages[item.page]) as img:
                sizes[(item.doc_id, item.page)] = img.size
        width, height = sizes[(item.doc_id, item.page)]
        x0, y0, x1, y1 = item.bbox
        if not all(isfinite(v) for v in item.bbox) or min(x0, x1, y0, y1) < 0 or max(x0, x1) > width or max(y0, y1) > height:
            raise HTTPException(422, "영역이 이미지 밖에 있습니다.")
        try:
            added.append(ManualMaskRegion(doc_id=item.doc_id, page=item.page, bbox=item.bbox))
        except ValidationError as exc:
            raise HTTPException(422, "영역의 크기를 확인해 주세요.") from exc
    touched = {r.doc_id for r in added}
    merged = [r for r in existing if r.doc_id in touched] + added
    for doc_id in touched:
        if sum(r.doc_id == doc_id for r in merged) > MAX_MANUAL_REGIONS:
            raise HTTPException(409, f"문서당 직접 지정은 {MAX_MANUAL_REGIONS}개까지 가능합니다.")
    return merged


def parse_cli_output(content: str | None, role: str) -> RawExtraction:
    try:
        result = RawExtraction.model_validate_json(content or "")
    except ValidationError as exc:
        raise HTTPException(422, f"{role} 역할의 CLI가 반환한 JSON을 확인해 주세요.") from exc
    if "items" not in result.model_fields_set:
        raise HTTPException(422, f"{role} 결과에 items 배열이 필요합니다.")
    return result


class LazyOcr:
    """사용자가 올린 실제 이미지를 읽는 OCR. 엔진은 처음 쓸 때 고르고, 없으면 사용자에게 보일 오류로 바꾼다."""
    name = "default-ocr"

    def __init__(self):
        self._engine: OcrEngine | None = None

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage:
        if self._engine is None:
            self._engine = get_default_ocr()
        return self._engine.read(image_path, doc_id, page)


class UploadFacts(BaseModel):
    """사용자가 직접 밝히는 사실(증빙으로 확인된 값이 아니다). 비워 두면 판단을 보류하고 확인을 요청한다."""
    industry: Industry | None = None
    seller_is_sports_facility_operator: bool | None = None
    return_reason: ReturnReason = ReturnReason.UNKNOWN
    user_declares_all_pages_submitted: bool = False

    @field_validator("industry")
    @classmethod
    def _gym_graph_does_not_handle_academy(cls, value):
        # 학원은 헬스장 그래프가 아니라 /api/hagwon 흐름으로만 처리한다(이전과 같이 이 경로에서는 거절).
        if value is not None and value is not Industry.GYM:
            raise ValueError("이 경로에서는 헬스장·PT만 처리합니다")
        return value


class UploadStart(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64)
    extraction: ExtractionChoice
    facts: UploadFacts = Field(default_factory=UploadFacts)


class UploadSupplement(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64)
    all_contract_pages_submitted: bool = False


def has_open_issue(out: RunOutcome, field: str) -> bool:
    """지금 사건이 해당 필드의 보완·충돌 이슈를 가지고 있는지. 질문 중(interrupt)이거나 보류로 끝난 사건 모두 본다."""
    issues = (out.interrupt or {}).get("issues") or out.values.get("issues") or []
    return any((issue.get("field") if isinstance(issue, dict) else issue.field) == field for issue in issues)


def open_issue_candidate_values(out: RunOutcome, field: str, kind: str) -> set[str]:
    """열려 있는 (field, kind) 질문이 내놓은 후보 값들. 질문이 없으면 빈 집합(= 어떤 값도 받지 않는다)."""
    issues = (out.interrupt or {}).get("issues") or out.values.get("issues") or []
    values: set[str] = set()
    for issue in issues:
        get = issue.get if isinstance(issue, dict) else (lambda key, default=None, i=issue: getattr(i, key, default))
        if get("field") == field and get("kind") == kind:
            values.update(str(c.get("value")) for c in get("candidates") or [])
    return values


def can_add_evidence(out: RunOutcome) -> bool:
    if out.values.get("pending_doc_ids"):
        return False
    return out.status == "completed" or (out.interrupt or {}).get("kind") in {
        "evidence_issue", "choose_arrival", "applicability_facts",
    }


class DemoService:
    def __init__(self, directory: Path, store: CaseStore, settings: Settings, saver: SqliteSaver):
        self.store = store
        self.directory = directory
        self.saver = saver
        self.evidence = DemoEvidence(directory / "documents")
        self.lock = Lock()
        self.chat_sessions: dict[str, ChatSession] = {}   # 사건별 채팅 후보(서버 메모리, 원문 비저장). TODO: chat/session.py 참고
        self.cli = SubscriptionCli(settings)
        self.supervisor = Supervisor(settings, self.cli, directory / runlog.FILE_NAME)
        self.runners = {
            scenario: CaseRunner(build_graph(Deps(self.evidence, self.evidence, directory / scenario, settings, self.cli),
                                             saver), store)
            for scenario in SCENARIOS
        }
        # 사용자가 올린 자료: 실제 OCR 을 쓰고 가상 대역 추출기는 쓰지 않는다(가상 대역은 가상 이미지만 읽을 수 있다).
        self.uploads = UploadStore(directory / "uploads")
        self.runners["upload"] = CaseRunner(build_graph(
            Deps(LazyOcr(), UnconfiguredVlm(), directory / "upload", settings, self.cli, keep_raw_ocr=False),
            saver), store)

    def delete_case(self, scenario: str, case_id: UUID) -> bool:
        """사건 전체를 지운다: 업로드 원본, 마스킹 이미지, 앱 DB(버전·근거·결과·초안·이벤트), 그래프 체크포인트, 메모리의 채팅 후보.
        원본 이미지만 지우는 것(처리 완료 시 자동)과 구분되는 '사용자가 요청하는 전체 삭제'다.
        파일을 먼저 지우고, 하나라도 못 지우면 OSError 를 올린다(기록은 남겨 다시 시도할 수 있게 한다)."""
        thread_id = f"{scenario}:{case_id}"
        with self.lock:
            owner = self.store.thread_for(str(case_id))
            if owner is not None and owner != thread_id:
                return False
            # 앱 DB와 체크포인트 저장 사이에 중단됐어도 다른 사건 경로로 삭제하지 않는다.
            with self.saver.cursor() as cursor:
                other = cursor.execute("SELECT 1 FROM checkpoints WHERE thread_id LIKE ? AND thread_id != ? LIMIT 1",
                                       (f"%:{case_id}", thread_id)).fetchone()
            if other:
                return False
            self.uploads.delete_for_case(str(case_id))
            workdir = self.directory / scenario / str(case_id)
            if workdir.is_dir():
                shutil.rmtree(workdir)
            existed = self.store.delete(str(case_id))
            self.saver.delete_thread(thread_id)
            self.chat_sessions.pop(str(case_id), None)
            self.store.checkpoint_deleted_data()
            with self.saver.cursor(transaction=False) as cursor:
                if cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise OSError("삭제 후 체크포인트 WAL 파일 정리를 완료하지 못했습니다.")
        return existed

    def agent_engines(self, choice: ExtractionChoice) -> dict[str, str]:
        if self.cli.settings.cli_enabled:
            routing = "구독 CLI · 필요시 키워드 분류"
        else:
            routing = "키워드 분류"
        law_search = "등록 판본 검색"
        if choice.mode == "cli":
            extraction = cli_model_label(choice.cli, choice.cli_model)
        elif choice.mode == "cli_auto":
            extraction = "구독 CLI 자동 추출 · 마스킹 승인 후 실행"
        else:
            extraction = "가상 대역"
        engines = {"총괄 에이전트": f"LangGraph · {routing}", "증빙 추출 에이전트": extraction}
        if choice.review_cli is not None:
            engines["증빙 교차 검토 에이전트"] = cli_model_label(choice.review_cli, choice.review_cli_model)
        if self.cli.settings.cli_enabled:
            engines["담당 설명 에이전트"] = "구독 CLI · 코드가 확인한 근거로 구성"
        engines.update({"증빙 검증기": "코드로 원문 대조, 충돌 및 누락 확인",
                        "법령 검색·환급 계산 도구": f"{law_search} · 코드로 적용 판정과 계산",
                        "사업자 산식 검산 도구": "코드로 공제 산식 탐색",
                        "문서 초안 작성·검증기": "템플릿 작성 · 코드로 검증"})
        return engines

    def discard_originals(self, out: RunOutcome) -> None:
        """사건 처리가 끝나면(다시 읽을 문서가 없을 때) 올린 원본을 지운다. 마스킹본과 확인한 값만 남는다."""
        if out.status == "completed" and not out.values.get("pending_doc_ids"):
            for upload_id in self.uploads.ids_for_docs(out.values.get("docs", [])):
                try:
                    self.uploads.delete(upload_id, for_case=True)
                except UploadError as exc:
                    raise _upload_error(exc) from exc

    def logged(self, case_id: UUID, scenario: Scenario, started: float, out: RunOutcome) -> DemoCase:
        """처리 요청의 화면 응답을 만들고 단계 기록을 남긴다. 금액, 증빙 본문, 이름은 쓰지 않는다."""
        case = self.view(case_id, scenario, out)
        choice, snapshot = case.extraction, case.snapshot
        waiting = out.interrupt.get("kind", "") if out.interrupt else ""
        if waiting in ("masking_review", "cli_import"):   # 아직 모델이 읽지 않았다
            steps = [{"name": "가리기 승인 대기" if waiting == "masking_review" else "결과 가져오기 대기",
                      "actor": "user", "status": "needs_user"}]
        else:
            model = choice.mode != "demo"
            steps = [{"name": "증빙 읽기", "actor": "model" if model else "code",
                      "provider": choice.cli if model else None, "model": choice.cli_model if model else None,
                      "status": "failed" if case.extraction_error else "needs_user" if waiting else "found"}]
        hold = sorted({issue.field for issue in case.issues if issue.field})
        if snapshot:
            hold = sorted({*hold, *(issue.field for issue in snapshot.issues if issue.field),
                           *(reason.code for reason in (snapshot.applicability.reasons if snapshot.applicability else []))})
            steps.append({"name": "환급액 계산", "actor": "code",
                          "status": "found" if snapshot.result.status == "OK" else "insufficient",
                          "evidence_ids": [f"gym_annex3_2:{snapshot.result.rule_version}"]})
        runlog.append(self.directory / runlog.FILE_NAME, {
            "kind": "case", "industry": "gym", "status": case.status, "waiting_for": waiting, "hold_reasons": hold,
            "version": snapshot.version if snapshot else None,
            "elapsed_ms": round((perf_counter() - started) * 1000), "steps": steps})
        return case

    def view(self, case_id: UUID, scenario: Scenario, out: RunOutcome) -> DemoCase:
        if scenario == "upload":
            self.discard_originals(out)
        history = self.store.history(str(case_id))
        documents, issues = [], []
        review_kind = ""
        if out.interrupt:
            review_kind = out.interrupt.get("kind", "")
            for doc in out.interrupt.get("docs", []):
                pages = [ReviewPage(**page, image_base64=b64encode(Path(path).read_bytes()).decode("ascii"))
                         for page, path in zip(doc["masked_pages"], doc["masked_images"], strict=True)]
                unreadable = [page.page for page in pages if is_unreadable(page.text)]
                documents.append(MaskReview(doc_id=doc["doc_id"], kind=doc.get("kind", ""),
                                            fingerprint=doc["fingerprint"], pages=pages,
                                            manual_count=doc.get("masking_summary", {}).get("manual", 0),
                                            unreadable_pages=unreadable,
                                            unreadable_notice=unreadable_message(unreadable) if unreadable else ""))
            issues = [Issue.model_validate(issue) for issue in out.interrupt.get("issues", [])]
        choice = out.values.get("extraction") or ExtractionChoice()
        engines = {**self.agent_engines(choice), **out.values.get("auto_cli_engines", {})}
        return DemoCase(case_id=case_id, scenario=scenario, status=out.status, issues=issues,
                        can_add_evidence=scenario == "upload" and can_add_evidence(out),
                        extraction=choice, agent_engines=engines,
                        masking=documents if review_kind == "masking_review" else [],
                        cli_docs=documents if review_kind == "cli_import" else [],
                        cli_instructions=extraction_instructions({d.doc_id: d.kind for d in documents})
                        if review_kind == "cli_import" else "",
                        cli_fallbacks=out.values.get("cli_fallbacks", {}),
                        extraction_error=out.interrupt["message"] if review_kind == "extraction_error" else "",
                        fact_questions=[FactQuestion(code=r["code"], message=r["message"], unblock=r.get("unblock", ""))
                                        for r in out.interrupt.get("reasons", [])] if review_kind == "applicability_facts" else [],
                        contract_pages=[ContractPages(doc_id=doc_id, reviewed_pages=review.reviewed_pages,
                                                      ocr_total_pages=review.declared_total_pages)
                                        for doc_id, review in out.values.get("contract_reviews", {}).items()]
                        if review_kind == "applicability_facts" else [],
                        extraction_handoffs=out.values.get("extraction_handoffs", []) if out.status == "interrupted" else [],
                        versions=[s.version for s in history],
                        snapshot=WebSnapshot.model_validate(history[-1], from_attributes=True)
                        if history and out.status == "completed" else None)

    def current(self, runner: CaseRunner, thread: str) -> RunOutcome:
        try:
            return runner.get(thread)
        except KeyError as exc:
            raise HTTPException(404, "사건을 찾을 수 없습니다.") from exc


def _cli_status(request: Request, *, refresh: bool = False, check_models: bool = False) -> dict:
    cli: SubscriptionCli = request.app.state.demo.cli
    states = cli.statuses(refresh=refresh or check_models)
    roles = ("supervisor", "worker", "extract", "review", "confirm")
    configured = {role: cli.configured(role) for role in roles}
    results = {}
    for route in dict.fromkeys(route for routes in configured.values() for route in routes):
        outcome = states[route.provider]
        if outcome == "connected":
            outcome = "model_unavailable" if cli.model_unavailable(route) else "unverified"
            if check_models and outcome == "unverified":
                try:
                    reply = cli.call(route, '도구 사용 없이 JSON 객체 {"ready":true}만 반환하세요.')
                    outcome = "ready" if reply == {"ready": True} else "invalid_response"
                except CliFailure as failure:
                    outcome = failure.code
        results[route] = outcome
    return {"providers": states, "roles": {role: [
        {"provider": route.provider, "model": route.model, "status": results[route]} for route in routes
    ] for role, routes in configured.items()},
            "default_mode": "cli_auto" if cli.available("extract") else "demo"}


def cli_status(request: Request, refresh: bool = False) -> dict:
    return _cli_status(request, refresh=refresh)


def check_cli_models(request: Request) -> dict:
    return _cli_status(request, check_models=True)


@router.post("/upload", response_model=DemoCase)
def start_upload(body: UploadStart, request: Request) -> DemoCase:
    started = perf_counter()
    """사용자가 올린 증빙으로 사건을 시작한다. 가상 대역은 올린 이미지를 읽을 수 없어 쓸 수 없다."""
    service: DemoService = request.app.state.demo
    if body.extraction.mode == "demo":
        raise HTTPException(409, "올린 자료는 가상 대역으로 읽을 수 없습니다. Claude Code 또는 Codex CLI를 선택해 주세요.")
    if body.extraction.mode == "cli_auto" and not has_model_consent(request):
        raise HTTPException(409, "마스킹된 증빙을 구독 CLI로 보내는 데 동의해 주세요.")
    if body.extraction.mode == "cli_auto" and not service.cli.available("extract"):
        raise HTTPException(409, "자동 추출에 연결된 구독 CLI와 설정된 1차 모델을 확인하거나 다른 방식을 선택해 주세요.")
    case_id = uuid4()
    with service.lock:
        try:
            docs = service.uploads.claim(body.upload_id, str(case_id))
        except UploadError as exc:
            raise _upload_error(exc) from exc
        # 해지 도달일은 미결 사항(legal-open-items 5항)이라 요청일 기준으로만 진행하고 결과에 확인 필요를 표시한다.
        # 화면에 도달 증빙을 고르는 입력이 아직 없어 물어보면 사건이 멈추므로 가상 사건과 같이 skip 으로 둔다.
        facts = {**body.facts.model_dump(mode="json", exclude_none=True), "arrival_choice": "skip"}
        thread = f"upload:{case_id}"
        out = service.runners["upload"].start(thread, str(case_id), UserReply(add_docs=docs, facts=facts),
                                              extraction=body.extraction)
        return service.logged(case_id, "upload", started, out)


@router.post("/upload/{case_id}/evidence", response_model=DemoCase)
def add_case_evidence(case_id: UUID, body: UploadSupplement, request: Request) -> DemoCase:
    started = perf_counter()
    service: DemoService = request.app.state.demo
    runner = service.runners["upload"]
    thread = f"upload:{case_id}"
    with service.lock:
        current = service.current(runner, thread)
        if body.upload_id in service.uploads.ids_for_docs(current.values.get("docs", [])):
            return service.logged(case_id, "upload", started, current)
        if not can_add_evidence(current):
            raise HTTPException(409, "현재 증빙의 처리를 마친 뒤에 보완 증빙을 붙일 수 있습니다.")
        try:
            docs = service.uploads.claim(body.upload_id, str(case_id))
        except UploadError as exc:
            raise _upload_error(exc) from exc
        docs = [doc.model_copy(update={"doc_id": f"{body.upload_id}_{doc.doc_id}"}) for doc in docs]
        facts = {}
        if any(doc.kind == "contract" for doc in docs):
            facts = {"user_declares_all_pages_submitted": body.all_contract_pages_submitted,
                     "declared_total_pages": None, "user_confirmed_absent": False, "found_clause_kind": None}
        run = runner.resume if current.status == "interrupted" else runner.update
        return service.logged(case_id, "upload", started, run(thread, UserReply(add_docs=docs, facts=facts)))


@router.post("/{scenario}", response_model=DemoCase)
def start(scenario: Scenario, request: Request, body: ExtractionChoice | None = None) -> DemoCase:
    started = perf_counter()
    service: DemoService = request.app.state.demo
    if body and body.mode == "cli_auto" and not has_model_consent(request):
        raise HTTPException(409, "마스킹된 증빙을 구독 CLI로 보내는 데 동의해 주세요. 동의 없이는 가상 대역만 쓸 수 있습니다.")
    if body and body.mode == "cli_auto" and not service.cli.available("extract"):
        raise HTTPException(409, "자동 추출에 연결된 구독 CLI와 설정된 1차 모델을 확인하거나 다른 방식을 선택해 주세요.")
    case_id = uuid4()
    with service.lock:
        try:
            docs = service.evidence.prepare(scenario)
        except FontNotFound as exc:
            raise HTTPException(409, "가상 증빙 이미지를 그리는 한글 폰트를 찾지 못했습니다. DEMO_FONT 환경변수에 .ttf 경로를 지정해 주세요.") from exc
        if scenario.startswith("vendor"):
            docs = [d for d in docs if d.kind != "receipt"]
        facts = dict(industry="gym", seller_is_sports_facility_operator=True, return_reason="personal",
                     version_resolution="manual_confirmed", user_declares_all_pages_submitted=True,
                     user_confirmed_absent=scenario != "contract", arrival_choice="skip",
                     found_clause_kind="refund_formula" if scenario == "contract" else None)
        thread = f"{scenario}:{case_id}"
        out = service.runners[scenario].start(thread, str(case_id), UserReply(add_docs=docs, facts=facts),
                                             extraction=body)
        return service.logged(case_id, scenario, started, out)


@router.get("/{scenario}/{case_id}", response_model=DemoCase)
def get_case(scenario: Scenario, case_id: UUID, request: Request) -> DemoCase:
    service: DemoService = request.app.state.demo
    with service.lock:
        out = service.current(service.runners[scenario], f"{scenario}:{case_id}")
        return service.view(case_id, scenario, out)


@router.delete("/{scenario}/{case_id}")
def delete_case(scenario: Scenario, case_id: UUID, request: Request) -> dict[str, bool]:
    """이 사건의 저장된 기록·체크포인트·마스킹 이미지를 모두 지운다. 되돌릴 수 없다."""
    service: DemoService = request.app.state.demo
    try:
        return {"deleted": service.delete_case(scenario, case_id)}
    except OSError as exc:
        raise HTTPException(503, "사건 자료의 삭제를 모두 완료하지 못했습니다. 다른 프로그램이 파일을 열고 있는지 확인한 뒤 다시 시도해 주세요.") from exc


@router.get("/{scenario}/{case_id}/cli-bundle")
def cli_bundle(scenario: Scenario, case_id: UUID, request: Request) -> Response:
    service: DemoService = request.app.state.demo
    with service.lock:
        out = service.current(service.runners[scenario], f"{scenario}:{case_id}")
        review = out.interrupt or {}
        if review.get("kind") != "cli_import":
            raise HTTPException(409, "마스킹을 승인한 뒤 CLI 요청 묶음을 내려받을 수 있습니다.")
        pages = []
        buffer = BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as bundle:
            for doc in review["docs"]:
                for page, path in zip(doc["masked_pages"], doc["masked_images"], strict=True):
                    filename = f"{doc['doc_id']}_p{page['page']}.png"
                    bundle.write(path, filename)
                    pages.append(PageText(doc["doc_id"], doc["kind"], page["page"], filename, page["text"]))
            bundle.writestr("extraction-request.txt", build_request(pages))
            if out.values["extraction"].review_cli:
                bundle.writestr("review-request.txt", build_request(pages, review=True))
    return Response(buffer.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="refundkeeper-cli-extraction.zip"',
        "Cache-Control": "no-store",
    })


@router.post("/{scenario}/{case_id}", response_model=DemoCase)
def act(scenario: Scenario, case_id: UUID, body: DemoAction, request: Request) -> DemoCase:
    started = perf_counter()
    service: DemoService = request.app.state.demo
    runner = service.runners[scenario]
    thread = f"{scenario}:{case_id}"
    with service.lock:
        current = service.current(runner, thread)
        review = current.interrupt or {}
        if body.action == "approve_masking" and review.get("kind") == "masking_review":
            expected = {d["doc_id"]: d["fingerprint"] for d in review["docs"]}
            if body.fingerprints != expected:
                raise HTTPException(409, "현재 화면의 마스킹 미리보기를 다시 확인해 주세요.")
            reply = UserReply(approve_masking=body.fingerprints)
        elif body.action == "import_cli" and review.get("kind") == "cli_import":
            expected = {d["doc_id"]: d["fingerprint"] for d in review["docs"]}
            if body.fingerprints != expected:
                raise HTTPException(409, "현재 승인된 문서 묶음을 확인해 주세요.")
            choice = current.values["extraction"]
            if choice.review_cli is None and (body.cli_review_output is not None or body.cli_fallback is not None):
                raise HTTPException(422, "이 사건에는 교차 검토 역할이 설정되어 있지 않습니다.")
            primary = parse_cli_output(body.cli_output, "1차 추출") if body.cli_fallback != "review" else None
            secondary = (parse_cli_output(body.cli_review_output, "교차 검토")
                         if choice.review_cli and body.cli_fallback != "primary" else None)
            reply = UserReply(approve_masking=expected, cli_extraction=primary, cli_review=secondary,
                              allow_single_cli=body.cli_fallback is not None)
        elif body.action == "retry_extraction" and (
            review.get("kind") == "extraction_error" or
            (current.status == "completed" and current.values.get("pending_doc_ids"))
        ):
            reply = UserReply()
        elif body.action == "add_manual_mask" and review.get("kind") == "masking_review":
            reply = UserReply(manual_masks=manual_regions_after_add(review, body.manual_masks,
                                                                    current.values.get("manual_masks", [])))
        elif body.action == "clear_manual_masks" and review.get("kind") == "masking_review":
            if body.doc_id not in {d["doc_id"] for d in review["docs"]}:
                raise HTTPException(404, "마스킹 확인 중인 문서가 아닙니다.")
            reply = UserReply(clear_manual_masks=[body.doc_id])
        elif (body.action == "use_manual_cli" and review.get("kind") == "extraction_error"
              and current.values["extraction"].mode == "cli_auto"):
            reply = UserReply(use_manual_cli=True)
        elif body.action == "set_options" and current.status == "completed" and not current.values.get("pending_doc_ids"):
            changed = {key: value for key, value in (("consultation_guided", body.consultation_guided),
                                                     ("want_certified_mail", body.want_certified_mail),
                                                     *((name, getattr(body, name)) for name, _code, _msg in SPECIAL_CONDITIONS))
                       if value is not None}
            if not changed:
                raise HTTPException(422, "변경할 선택 항목이 없습니다.")
            reply = UserReply(facts=changed)
        elif body.action == "answer_special_condition" and body.condition_field and body.condition_present is not None:
            questions = current.values.get("issues", [])
            if current.values.get("pending_doc_ids") or not any(
                    issue.field == body.condition_field and issue.kind == "ask_special_condition" for issue in questions):
                raise HTTPException(409, "현재 확인을 요청한 계약 조건이 아닙니다.")
            reviewed = set(current.values["user_facts"].reviewed_special_conditions)
            reviewed.add(body.condition_field)
            reply = UserReply(facts={body.condition_field: body.condition_present, "reviewed_special_conditions": sorted(reviewed)})
        elif body.action == "answer_facts" and review.get("kind") == "applicability_facts":
            facts = {"user_confirmed_absent": True} if body.confirmed_no_refund_clause else {}
            if body.confirmed_refund_clause:
                facts.update(user_confirmed_present=True, user_confirmed_absent=False)
            if body.declared_total_pages is not None:
                facts["declared_total_pages"] = body.declared_total_pages
            if body.declared_pages_by_doc:
                known = set(current.values.get("contract_reviews", {}))
                if not set(body.declared_pages_by_doc) <= known or any(
                        not 1 <= total <= 200 for total in body.declared_pages_by_doc.values()):
                    raise HTTPException(422, "계약서 문서와 쪽수(1~200)를 확인해 주세요.")
                facts["declared_pages_by_doc"] = body.declared_pages_by_doc
            values = {name: value.isoformat() for name, value in
                      (("contract_start", body.contract_start), ("contract_end", body.contract_end)) if value is not None}
            if body.contract_start and body.contract_end and body.contract_end < body.contract_start:
                raise HTTPException(422, "계약 종료일이 시작일보다 앞설 수 없습니다.")
            if not facts and not values:
                raise HTTPException(422, "알려 주실 내용을 하나 이상 입력해 주세요.")
            reply = UserReply(facts=facts, field_values=values)
        elif (body.action == "answer_facts" and body.confirmed_refund_clause and current.status == "completed"
              and not current.values.get("pending_doc_ids") and any(doc.kind == "contract" for doc in current.values.get("docs", []))):
            reply = UserReply(facts={"user_confirmed_present": True, "user_confirmed_absent": False})
        elif (body.action == "answer_field" and body.paid_amount is not None
              and (has_open_issue(current, "paid_amount") or any(
                  reason.code == "DEPOSIT_IN_PAID_AMOUNT"
                  for reason in (current.values["applicability"].reasons if current.values.get("applicability") else ())
              ))):
            amount = str(body.paid_amount)
            facts = {"confirmed_amount_excluding_deposit": amount} if body.confirm_paid_excludes_deposit else {}
            reply = UserReply(field_values={"paid_amount": amount}, facts=facts)
        elif body.action == "answer_field" and body.contract_start is not None and has_open_issue(current, "contract_start"):
            candidates = (open_issue_candidate_values(current, "contract_start", "choose_start_date")
                          | open_issue_candidate_values(current, "contract_start", "conflict"))
            if body.contract_start.isoformat() not in candidates and not body.independently_confirmed_start:
                raise HTTPException(422, "질문에 제시된 날짜를 선택하거나 별도로 확인한 날짜라고 알려 주세요.")
            if not 2000 <= body.contract_start.year <= 2100:
                raise HTTPException(422, "이용 시작일의 연도를 확인해 주세요.")
            facts = {"payment_timing_confirmation": body.payment_timing_confirmation} if body.payment_timing_confirmation else {}
            if body.confirmed_payment_date:
                facts["confirmed_payment_date"] = body.confirmed_payment_date.isoformat()
            reply = UserReply(field_values={"contract_start": body.contract_start.isoformat()}, facts=facts)
        elif body.action == "answer_field" and body.contract_end is not None and has_open_issue(current, "contract_end"):
            reply = UserReply(field_values={"contract_end": body.contract_end.isoformat()})   # 종료일이 충돌일 때 사용자가 하나로 확인
        elif body.action == "answer_field" and body.termination_requested_at is not None and has_open_issue(current, "termination_requested_at"):
            requested = body.termination_requested_at.replace(tzinfo=None, second=0, microsecond=0)
            if not 2000 <= requested.year <= 2100:
                raise HTTPException(422, "해지 요청 일시의 연도를 확인해 주세요.")
            reply = UserReply(field_values={"termination_requested_at": requested.strftime("%Y-%m-%d %H:%M")})
        elif (body.action == "answer_field" and body.termination_arrived_at is not None
              and current.status == "completed" and not current.values.get("pending_doc_ids")):
            arrived = body.termination_arrived_at.replace(tzinfo=None, second=0, microsecond=0)
            reply = UserReply(field_values={"termination_arrived_at": arrived.strftime("%Y-%m-%d %H:%M")})
        elif (body.action == "answer_field" and (body.contract_days is not None or body.contract_sessions is not None)
              and (has_open_issue(current, "period_type")
                   or (body.contract_days is not None and has_open_issue(current, "contract_days"))
                   or (body.contract_sessions is not None and has_open_issue(current, "contract_sessions")))):
            if body.contract_days is not None and body.contract_sessions is not None:
                raise HTTPException(422, "총 이용일수와 총 이용횟수 중 하나만 알려 주세요.")
            name, value = (("contract_days", body.contract_days) if body.contract_days is not None
                           else ("contract_sessions", body.contract_sessions))
            reply = UserReply(field_values={name: str(value)})
        elif body.action == "hold" and current.status == "interrupted":
            reply = UserReply(hold=True)
        elif body.action == "add_receipt" and scenario.startswith("vendor") and (
            not review.get("docs") and review.get("kind") != "extraction_error"
        ):
            if any(doc.kind == "receipt" for doc in current.values.get("docs", [])):
                raise HTTPException(409, "이 사건에 영수증이 이미 추가되었습니다.")
            docs = service.evidence.prepare(scenario)
            reply = UserReply(add_docs=[d for d in docs if d.kind == "receipt"])
        else:
            raise HTTPException(409, "현재 사건 상태에서 선택할 수 없는 작업입니다.")
        choice = current.values.get("extraction")
        if (body.action in {"approve_masking", "retry_extraction"} and choice and choice.mode == "cli_auto"
                and not has_model_consent(request)):
            raise HTTPException(409, "마스킹된 증빙을 구독 CLI로 보내려면 다시 동의해 주세요.")
        run = runner.resume if current.status == "interrupted" else runner.update
        return service.logged(case_id, scenario, started, run(thread, reply))


@router.get("/{scenario}/{case_id}/versions/{version}", response_model=WebSnapshot)
def get_version(scenario: Scenario, case_id: UUID, version: int, request: Request) -> WebSnapshot:
    service: DemoService = request.app.state.demo
    with service.lock:
        service.current(service.runners[scenario], f"{scenario}:{case_id}")
        for snapshot in service.store.history(str(case_id)):
            if snapshot.version == version:
                return WebSnapshot.model_validate(snapshot, from_attributes=True)
    raise HTTPException(404, "저장된 결과 버전을 찾을 수 없습니다.")


CHAT_NOTICE = ("붙여넣은 대화는 먼저 개인정보를 가린 뒤 후보만 찾습니다. 후보는 제안일 뿐이며, 직접 확인한 값만 사건에 반영됩니다. "
               "해지 도달일은 후보로만 보여 드리고 확정하지 않습니다(확인 필요).")


class ChatPreviewRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_CHAT_CHARS)


class ChatPreview(BaseModel):
    masked_text: str
    fingerprint: str
    masking_summary: dict[str, int]
    model_available: bool
    notice: str = CHAT_NOTICE


class ChatSubmit(ChatPreviewRequest):
    approved_fingerprint: str | None = Field(default=None, max_length=64)   # 마스킹 미리보기를 확인했다는 표시


class ChatView(BaseModel):
    engine: str
    notes: list[str]
    masking_summary: dict[str, int]
    discarded: int
    entries: list[ChatEntry]
    notice: str = CHAT_NOTICE


class ChatConfirm(BaseModel):
    candidate_id: str = Field(max_length=20)


class ChatConfirmResult(BaseModel):
    chat: ChatView
    case: DemoCase | None = None          # 사건 값이 바뀐 경우에만 새 결과


def _chat_view(session: ChatSession) -> ChatView:
    return ChatView(engine=session.engine, notes=session.notes, masking_summary=session.masking_summary,
                    discarded=session.discarded, entries=session.entries)


def _chat_route(service: DemoService):
    """구독 CLI 가 켜져 있고 연결된 경우에만 모델 경로를 쓴다. 아니면 None(규칙 후보)."""
    if not service.cli.settings.cli_enabled:
        return None
    routes = service.cli.available("worker")
    return routes[0] if routes else None


@router.post("/{scenario}/{case_id}/clause-candidates")
def clause_candidates(scenario: Scenario, case_id: UUID, request: Request) -> dict:
    """승인된 계약서 텍스트의 후보만 반환한다. 산식과 사건 기록을 수정하지 않는다."""
    if not has_model_consent(request):
        raise HTTPException(409, "마스킹된 계약서 텍스트를 구독 CLI로 보내는 데 동의해 주세요.")
    service: DemoService = request.app.state.demo
    with service.lock:
        current = service.current(service.runners[scenario], f"{scenario}:{case_id}")
        values = current.values
        doc_ids = [doc.doc_id for doc in values.get("docs", []) if doc.kind == "contract"]
        try:
            fingerprints = _fingerprints(values, doc_ids)
        except OSError:
            raise HTTPException(409, "승인했던 마스킹 자료를 읽을 수 없습니다. 증빙을 다시 제출해 주세요.") from None
        approvals = values.get("masking_approvals", {})
        if not doc_ids or values.get("pending_doc_ids") or any(
            approvals.get(doc_id) != fingerprints[doc_id] for doc_id in doc_ids
        ):
            raise HTTPException(409, "계약서 마스킹을 승인하고 추출을 마친 뒤 후보를 찾을 수 있습니다.")
        route = _chat_route(service)
        if route is None:
            return {"status": "unavailable", "candidates": []}
        masked = [page for page in values.get("masked_pages", []) if page.doc_id in fingerprints]
        if not masked or len(masked) > 20 or sum(len(page.text) for page in masked) > 20_000:
            return {"status": "scope_limit", "candidates": []}
        # 문서마다 1쪽부터 번호가 겹치므로 모델과 검증기에 동일한 일련번호를 사용한다.
        numbered = [page.model_copy(update={"page": number}) for number, page in enumerate(masked, 1)]
        ask = subscription_model_fn(service.cli, route)
        try:
            claims = verified_claims(ask(build_prompt(numbered)), numbered)
        except Exception:
            return {"status": "model_error", "candidates": []}
        raw = {(page.doc_id, page.page): page for page in values.get("raw_pages", [])}
        candidates = []
        for claim in claims:
            quote = claim["quote"]
            if MASK_TOKEN in quote:
                continue
            page = masked[claim["page"] - 1]
            original = raw.get((page.doc_id, page.page))
            if original and not verified_claims({"claims": [{**claim, "page": page.page}]}, [original]):
                continue
            evidence = locate_quote(quote, [page], page.doc_id, page.page)
            if evidence is None:
                continue
            candidates.append({**claim, "doc_id": page.doc_id, "page": page.page,
                               "bbox": evidence.bbox, "page_size": [page.width, page.height]})
        return {"status": "review_required", "candidates": candidates}


@router.post("/{scenario}/{case_id}/chat/preview", response_model=ChatPreview)
def chat_preview(scenario: Scenario, case_id: UUID, body: ChatPreviewRequest, request: Request) -> ChatPreview:
    service: DemoService = request.app.state.demo
    with service.lock:
        service.current(service.runners[scenario], f"{scenario}:{case_id}")
        masked, summary = mask_text(body.text)
        return ChatPreview(masked_text=masked, fingerprint=masked_fingerprint(masked), masking_summary=summary,
                           model_available=_chat_route(service) is not None)


@router.post("/{scenario}/{case_id}/chat", response_model=ChatView)
def chat_candidates(scenario: Scenario, case_id: UUID, body: ChatSubmit, request: Request) -> ChatView:
    service: DemoService = request.app.state.demo
    with service.lock:
        service.current(service.runners[scenario], f"{scenario}:{case_id}")
        masked, _ = mask_text(body.text)
        model_fn = None
        note = ""
        # 모델 경로는 사용자가 이 마스킹본을 확인했다는 지문이 일치할 때만 연다(마스킹 확인 게이트 유지).
        if body.approved_fingerprint is not None:
            if not has_model_consent(request):
                raise HTTPException(409, "마스킹된 대화를 구독 CLI로 보내는 데 동의해 주세요.")
            route = _chat_route(service)
            if body.approved_fingerprint != masked_fingerprint(masked):
                raise HTTPException(409, "현재 마스킹 미리보기를 다시 확인해 주세요.")
            if route is None:
                note = "구독 CLI를 쓸 수 없어 규칙 기반 후보로 찾았습니다."
            else:
                model_fn = subscription_model_fn(service.cli, route)
        extraction = extract_chat_candidates(body.text, model_fn)
        if note:
            extraction.notes.append(note)
        session = build_session(extraction)
        service.chat_sessions[str(case_id)] = session       # 원문·마스킹 원문은 저장하지 않는다
        return _chat_view(session)


@router.post("/{scenario}/{case_id}/chat/confirm", response_model=ChatConfirmResult)
def chat_confirm(scenario: Scenario, case_id: UUID, body: ChatConfirm, request: Request) -> ChatConfirmResult:
    service: DemoService = request.app.state.demo
    runner = service.runners[scenario]
    thread = f"{scenario}:{case_id}"
    with service.lock:
        current = service.current(runner, thread)
        session = service.chat_sessions.get(str(case_id))
        if session is None:
            raise HTTPException(404, "확인할 대화 후보가 없습니다. 대화를 먼저 붙여넣어 주세요.")
        case = current.values.get("case")
        status = getattr(getattr(case, "termination_requested_at", None), "status", None)
        try:
            values = confirm_candidate(session, body.candidate_id, str(status) if status is not None else None)
        except ChatConfirmError as exc:
            raise HTTPException(exc.status, exc.message) from exc
        if not values:
            return ChatConfirmResult(chat=_chat_view(session))
        if current.status != "completed" or current.values.get("pending_doc_ids"):
            entry = next(e for e in session.entries if e.id == body.candidate_id)
            entry.confirmed = False
            raise HTTPException(409, "증빙 처리가 끝난 뒤에 대화 값을 사건에 반영할 수 있습니다.")
        out = runner.update(thread, UserReply(field_values=values))
        return ChatConfirmResult(chat=_chat_view(session), case=service.view(case_id, scenario, out))


@router.get("/{scenario}/{case_id}/timeline.ics")
def timeline_ics(scenario: Scenario, case_id: UUID, request: Request, version: int | None = None) -> Response:
    service: DemoService = request.app.state.demo
    with service.lock:
        service.current(service.runners[scenario], f"{scenario}:{case_id}")
        history = service.store.history(str(case_id))
    snapshot = next((s for s in history if s.version == version), None) if version is not None else (
        history[-1] if history else None)
    timeline = snapshot_timeline(snapshot) if snapshot else None
    if snapshot is None or timeline is None or not any(e.day for e in timeline.events):
        raise HTTPException(404, "내려받을 일정이 없습니다. 환급 기한이 계산된 결과가 필요합니다.")
    return Response(timeline_to_ics(timeline, str(case_id), snapshot.created_at), media_type="text/calendar",
                    headers={"Content-Disposition": 'attachment; filename="refundkeeper-timeline.ics"',
                             "Cache-Control": "no-store"})


@router.post("/{scenario}/{case_id}/follow-up", response_model=FollowupResponse)
def follow_up(scenario: Scenario, case_id: UUID, body: FollowupRequest, request: Request) -> FollowupResponse:
    service: DemoService = request.app.state.demo
    with service.lock:
        out = service.current(service.runners[scenario], f"{scenario}:{case_id}")
        if out.interrupt and out.interrupt.get("kind") in {"masking_review", "cli_import", "extraction_error"}:
            return FollowupResponse(message="현재 증빙의 마스킹 확인과 추출을 마친 뒤 질문할 수 있습니다.")
        history = service.store.history(str(case_id))
        if body.version is not None:
            snapshot = next((s for s in history if s.version == body.version), None)
            if snapshot is None:
                raise HTTPException(404, "저장된 결과 버전을 찾을 수 없습니다.")
        elif out.status == "completed" and history:
            snapshot = history[-1]
        else:
            return FollowupResponse(message="증빙 보완 또는 보류 결과 저장 후에 이 사건의 근거를 조회할 수 있습니다.")
    return service.supervisor.answer(body.question, snapshot, has_model_consent(request))


uploads_router = APIRouter(prefix="/demo/uploads")


def _upload_error(exc: UploadError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@uploads_router.post("")
def create_upload(request: Request) -> dict[str, str]:
    service: DemoService = request.app.state.demo
    try:
        return {"upload_id": service.uploads.create()}
    except UploadError as exc:
        raise _upload_error(exc) from exc


@uploads_router.post("/{upload_id}/pages")
async def add_upload_page(upload_id: str, kind: str, request: Request, doc_id: str | None = None) -> dict:
    """이미지 한 쪽을 원본 바이트 그대로 받는다(요청 본문 = 이미지). 크기는 읽는 도중에도 끊는다."""
    service: DemoService = request.app.state.demo
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_FILE_BYTES:
        raise HTTPException(413, "파일이 너무 큽니다.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FILE_BYTES:
            raise HTTPException(413, "파일이 너무 큽니다.")
    try:
        saved_doc, page = service.uploads.add_page(upload_id, kind, bytes(body), doc_id)
    except UploadError as exc:
        raise _upload_error(exc) from exc
    return {"doc_id": saved_doc, "page": page}


@uploads_router.delete("/{upload_id}")
def delete_upload(upload_id: str, request: Request) -> dict[str, bool]:
    service: DemoService = request.app.state.demo
    try:
        return {"deleted": service.uploads.delete(upload_id)}
    except UploadError as exc:
        raise _upload_error(exc) from exc


@uploads_router.delete("/{upload_id}/documents/{doc_id}")
def discard_upload_document(upload_id: str, doc_id: str, request: Request) -> dict[str, bool]:
    service: DemoService = request.app.state.demo
    try:
        return {"deleted": service.uploads.discard_last_document(upload_id, doc_id)}
    except UploadError as exc:
        raise _upload_error(exc) from exc
