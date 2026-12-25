"""LangGraph 상태와 사용자 입력/응답 모델.

체크포인터가 직렬화하므로 상태에는 Pydantic 모델·기본형만 둔다(OCR 엔진·VLM 같은 객체는 상태에 넣지 않는다).
"""
import operator
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

from refundkeeper.evidence.log import EvidenceLogEntry
from refundkeeper.extract.masking import ManualMaskRegion, MaskingReport
from refundkeeper.extract.ocr import OcrPage
from refundkeeper.extract.pipeline import DocInput, VerifiedDocument
from refundkeeper.extract.repair import ExtractionHandoff, RepairTarget
from refundkeeper.extract.vlm import ExtractionChoice, RawExtraction, RawItem
from refundkeeper.rules.deadline import DeadlineInfo
from refundkeeper.rules.applicability import Industry, ReturnReason, VersionResolution
from refundkeeper.rules.day_count import DayCountPolicy
from refundkeeper.schemas.case import Case
from refundkeeper.schemas.draft import Draft, DraftReview
from refundkeeper.schemas.promotion import Promotion
from refundkeeper.schemas.result import ApplicabilityResult, RuleResult
from refundkeeper.schemas.review import ClauseKind, ContractDocumentReview
from refundkeeper.seller_formula.check import SellerCheck


class UserFacts(BaseModel):
    """사용자가 진술·확인하는 사실. 증빙으로 확인된 값이 아니며, 적용 요건 판정의 입력이 된다."""
    industry: Industry | None = None
    seller_is_sports_facility_operator: bool | None = None
    return_reason: ReturnReason = ReturnReason.UNKNOWN
    version_resolution: VersionResolution = VersionResolution.UNRESOLVED
    declared_total_pages: int | None = None           # 계약서·약관 전체 쪽수(사용자 선언, 계약 문서가 하나일 때)
    declared_pages_by_doc: dict[str, int] = Field(default_factory=dict)   # 계약 문서별 전체 쪽수(사용자 선언, 문서가 여러 개일 때)
    user_declares_all_pages_submitted: bool = False   # (a)
    user_confirmed_absent: bool = False               # (c)
    user_confirmed_present: bool = False
    found_clause_kind: ClauseKind | None = None       # 발견된 조항의 종류(추출기/사용자 지정)
    contract_day_policy: DayCountPolicy | None = None  # 계약서가 일수 계산 방식을 명시한 경우
    # 해지 도달 증빙 선택: pending 이면 도달 증빙이 없을 때 한 번 묻는다. skip 은 요청일 기준으로만 진행.
    period_type: Literal["term", "sessions"] | None = None   # 기간제/횟수제. None 이면 계약서 필드로 추론
    payment_timing_confirmation: Literal["postpaid", "repaid", "delayed_approval", "other", "unknown"] | None = None
    confirmed_payment_date: date | None = None         # 사용자가 확인한 거래일, 적용 날짜를 자동 변경하지 않는다.
    arrival_choice: Literal["pending", "skip"] = "pending"
    want_certified_mail: bool = False     # 내용증명 문안도 받기(선택)
    # 한국소비자원 상담에서 피해구제 신청 안내를 받았는가. True 일 때만 피해구제 준비 자료를 만든다.
    consultation_guided: bool = False
    user_requested_reply_date: date | None = None     # 사용자가 정하는 회신 요청일(법정 기한과 별개)
    # 가입 프로모션: 사용자가 직접 알려 준 혜택. 증빙이 아니므로 항상 USER_STATED 로만 반영한다.
    declared_promotions: list[Promotion] = Field(default_factory=list)
    # pending 이면 서비스 기간 후보('12+3' 등 단위 없는 표기)가 있을 때 한 번 묻는다. skip 은 그 후보를 무시하고 진행.
    promotion_choice: Literal["pending", "skip"] = "pending"
    # 계약서의 총 이용일수에 서비스 기간이 포함돼 있는가. 법 해석이 아니라 문서의 사실이다. None 이면 모름.
    contract_days_includes_service: bool | None = None
    # 이 도구가 계산하지 않는 계약 조건(사용자 진술). True 이면 적용 요건 판정이 금액 대신 보류한다(rules/applicability.SPECIAL_CONDITIONS).
    receipt_includes_deposit: bool = False
    confirmed_amount_excluding_deposit: Decimal | None = None
    membership_paused: bool = False
    membership_transferred: bool = False
    prior_refund_received: bool = False
    bundled_with_other_service: bool = False
    reviewed_special_conditions: list[str] = Field(default_factory=list)

    @field_validator("declared_promotions", mode="before")
    @classmethod
    def _declared_are_user_stated(cls, value):
        """사용자 선언은 증빙이 아니다. 어떤 status·evidence 를 보내도 USER_STATED·증빙 없음으로 바꿔 받는다
        (confirmed 를 보냈다고 예외로 그래프가 멈추지 않게 하고, 사용자가 스스로 확정치를 만들 수 없게 한다)."""
        out = []
        for item in value or []:
            data = item.model_dump() if isinstance(item, Promotion) else dict(item)
            data.update(status="user_stated", updated_by="user", evidence=[])
            out.append(data)
        return out


class UserReply(BaseModel):
    """그래프에 들어가는 모든 사용자 입력(최초 제출, interrupt 재개 값, 사후 수정)."""
    add_docs: list[DocInput] = Field(default_factory=list)   # 증빙 추가 (같은 doc_id 면 교체)
    field_values: dict[str, str] = Field(default_factory=dict)  # 값 수정/직접 입력: {필드명: 값}
    facts: dict[str, Any] = Field(default_factory=dict)      # UserFacts 일부 갱신
    hold: bool = False                                        # True: 지금은 더 못 채움 → 보류 결과로 진행
    # 마스킹 결과 확인(승인): {doc_id: 사용자에게 보여준 마스킹 지문}. 지문이 현재 마스킹본과 같을 때만 유효하다.
    approve_masking: dict[str, str] = Field(default_factory=dict)
    # 사용자가 직접 추가로 가리는 영역. 영역이 들어온 doc_id 는 기존 수동 영역을 이 목록으로 교체한다.
    manual_masks: list[ManualMaskRegion] = Field(default_factory=list)
    clear_manual_masks: list[str] = Field(default_factory=list)   # 수동 영역을 모두 지울 doc_id
    cli_extraction: RawExtraction | None = None
    cli_review: RawExtraction | None = None
    allow_single_cli: bool = False
    use_manual_cli: bool = False


class Issue(BaseModel):
    field: str
    kind: str                       # missing | conflict | choose_arrival
    message: str
    blocking: bool = True           # False: 계산을 막지 않는 질문(예: 도달 증빙 선택)
    unblock: str = ""               # 무엇이 바뀌면 다시 계산할 수 있는가
    candidates: list[dict[str, str]] = Field(default_factory=list)


class Snapshot(BaseModel):
    version: int
    created_at: str
    fingerprint: str
    case: Case
    user_facts: UserFacts
    applicability: ApplicabilityResult
    result: RuleResult
    drafts: list[Draft]
    draft_review: DraftReview | None = None
    extraction_handoffs: list[ExtractionHandoff] = Field(default_factory=list)
    cli_fallbacks: dict[str, str] = Field(default_factory=dict)
    issues: list[Issue]
    seller_formula: SellerCheck | None = None
    contract_reference: RuleResult | None = None
    deadlines: dict[str, DeadlineInfo] = Field(default_factory=dict)
    evidence_log: list[EvidenceLogEntry] = Field(default_factory=list)   # 증빙 추가·교체 이력(구형 스냅샷은 빈 목록)


class GraphState(TypedDict, total=False):
    case_id: str
    extraction: ExtractionChoice
    extraction_error: str
    auto_cli_partial: dict[str, Any]
    auto_cli_engines: dict[str, str]
    extraction_handoffs: list[ExtractionHandoff]
    cli_fallbacks: dict[str, str]
    retry_doc_ids: list[str]
    retry_targets: list[RepairTarget]
    retry_attempted: list[RepairTarget]
    retry_round: int
    retry_stalled: bool
    incoming: UserReply | None
    docs: list[DocInput]
    pending_doc_ids: list[str]            # 아직 OCR/추출하지 않은 문서
    raw_pages: list[OcrPage]              # 마스킹 전 OCR 원문(로컬 전용, 외부 전송 금지)
    contract_reviews: dict[str, ContractDocumentReview]  # 계약서별 쪽수와 조항 발견 여부
    masked_pages: list[OcrPage]
    masked_images: list[Any]
    masking: MaskingReport
    manual_masks: list[ManualMaskRegion]  # 사용자 지정 추가 마스킹 영역(전 문서)
    masked_doc_ids: list[str]             # OCR·마스킹을 끝낸 문서
    masking_approvals: dict[str, str]     # 사용자가 확인한 {doc_id: 마스킹 지문}
    masking_prompts: int                  # 마스킹 확인을 요청한 횟수(max_masking_prompts)
    raw_items: list[RawItem]
    verified_docs: dict[str, VerifiedDocument]  # 실제 업로드에서 원문 대조를 끝낸 항목
    user_values: dict[str, str]
    value_conflicts: list[dict]            # 증빙 값과 사용자 진술이 달라 열려 있는 충돌: {field, evidence[], user}
    value_resolutions: dict[str, dict]     # 해소 기록: {field: {choice, evidence[], user}} (해소 당시의 두 값과 선택)
    explicit_fields: list[str]              # 사용자가 직접 입력·정정한 필드(증빙과 달라도 명시 선택으로 본다)
    user_facts: UserFacts
    case: Case
    rejected: list[tuple[str, str]]
    issues: list[Issue]
    hold: bool
    ask_count: int                        # 이번 실행에서 사용자에게 다시 물은 횟수(최대 max_interrupts)
    deadlines: dict[str, DeadlineInfo]    # 제21조의3 기한: 반환사유 발생일 기준별
    applicability: ApplicabilityResult
    result: RuleResult
    seller_formula: SellerCheck
    contract_reference: RuleResult
    verification: dict[str, Any]
    drafts: list[Draft]
    draft_review: DraftReview
    history: Annotated[list[Snapshot], operator.add]   # 버전 스냅샷(이전 계산·초안 보관)
    events: Annotated[list[dict[str, str]], operator.add]  # 이벤트 로그
    evidence_log: Annotated[list[EvidenceLogEntry], operator.add]  # 증빙 추가·교체 이력(시간순)
