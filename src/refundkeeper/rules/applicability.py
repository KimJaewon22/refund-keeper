"""적용 요건 판정. 계산보다 먼저 실행한다 (명세 5.4).

원칙
- 근거가 없으면 NEEDS_CONFIRMATION. 계약서 미제출·일부 페이지 제출을 "약정 없음"으로 판단하지 않는다.
- 약정 부재(refund_terms_absent)는 (a) 전 페이지 제출 (b) 추출기가 조항을 못 찾음 (c) 사용자 확인 — 셋 모두 필요.
- 나목은 폐업·휴업 등 영업 계속 불가가 확인될 때만. "사업자 귀책 일반"으로 확장하지 않는다.

TODO(법령 해석 필요, 임의 결정 금지)
- 판본 선택(반환사유 발생일 기준인지 신청일 기준인지)은 법적 판단이라 정하지 않는다. 다만 법제처 연혁 원문 대조 결과
  두 판본(2016-08-02 신설, 2024-08-27 개정 표기)의 별표 본문이 같아(amount_impact=none) 금액에는 영향이 없다.
  amount_impact 가 none 이 아니거나 시행일이 등록되지 않은 판본이 있으면 다시 VERSION_UNCONFIRMED 로 막는다.
- "1년 이상" 판정은 달력 기준(시작일 + 1년 미만 여부)이나, 말일 산입 여부 등 법적 해석은 확인 필요.
  1년 이상이면 항상 NEEDS_CONFIRMATION 이다.
- 반환 약정이 있을 때 별표와의 관계: 약정이 있으면 NEEDS_CONFIRMATION 으로만 둔다.
"""
from datetime import date, timedelta
from enum import StrEnum

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, Field

from refundkeeper.rules.registry import Registry, get_registry
from refundkeeper.schemas.result import Applicability, ApplicabilityResult, Reason
from refundkeeper.schemas.review import RefundTermsReview


class Industry(StrEnum):
    GYM = "gym"
    PILATES = "pilates"
    YOGA = "yoga"
    OTHER = "other"
    ACADEMY = "academy"  # 학원·교습소(제한 범위). settings.hagwon_enabled 가 켜진 경우에만 입력으로 받는다. 헬스장 판정은 쓰지 않는다.


class ReturnReason(StrEnum):
    PERSONAL = "personal"                      # 가목: 일반이용자 본인 사정
    BUSINESS_DISCONTINUED = "business_discontinued"  # 나목: 폐업·휴업 등 영업 계속 불가
    SELLER_FAULT_OTHER = "seller_fault_other"  # 그 밖의 사업자 귀책 — 나목으로 확장하지 않음
    UNKNOWN = "unknown"


class VersionResolution(StrEnum):
    AUTO_BY_DATE = "auto_by_date"          # 시행일 비교로 자동 결정(시행일 확인 후에만 가능)
    MANUAL_CONFIRMED = "manual_confirmed"  # 사용자/검토자가 판본을 확인
    UNRESOLVED = "unresolved"


class ApplicabilityFacts(BaseModel):
    industry: Industry | None = None
    seller_is_sports_facility_operator: bool | None = None  # 사업자 유형 확인
    return_reason: ReturnReason = ReturnReason.UNKNOWN
    refund_terms_review: RefundTermsReview = Field(default_factory=RefundTermsReview)
    usage_term_start: date | None = None   # 계약상 이용기간 첫날
    usage_term_end: date | None = None     # 계약상 이용기간 마지막날(말일 포함)
    version_resolution: VersionResolution = VersionResolution.UNRESOLVED
    # 이 규칙이 계산하지 않는 계약 조건(사용자 진술). 하나라도 True 면 금액을 내지 않고 보류한다. 기본값은 모두 False(출력 불변).
    receipt_includes_deposit: bool = False       # 결제 금액에 보증금이 섞여 있다
    membership_paused: bool = False              # 일시정지(이용 기간 조정)가 있었다
    membership_transferred: bool = False         # 회원권을 양도했거나 양수받았다
    prior_refund_received: bool = False          # 이미 일부를 환급받았다
    bundled_with_other_service: bool = False     # 다른 상품·서비스와 묶어 결제했다


# 계산하지 않는 계약 조건: (필드, 사유 코드, 보류 메시지). 배분·기간 조정·잔액 계산 규칙은 근거가 없어 만들지 않는다.
# TODO(열린 질문): 결합상품 결제액 배분, 일시정지 기간 처리, 양도 시 권리관계, 기환급액 반영은 법적 해석 확인 후 규칙화한다.
SPECIAL_CONDITIONS: tuple[tuple[str, str, str], ...] = (
    ("receipt_includes_deposit", "DEPOSIT_IN_PAID_AMOUNT",
     "결제 금액에 보증금이 포함돼 있습니다. 환급 산식의 이용료는 보증금을 제외한 금액이라 결제 총액을 그대로 쓸 수 없습니다."),
    ("membership_paused", "MEMBERSHIP_PAUSED",
     "일시정지가 있었던 계약입니다. 정지 기간을 이용기간에서 어떻게 다룰지 이 도구는 정하지 않아 금액을 계산하지 않습니다."),
    ("membership_transferred", "MEMBERSHIP_TRANSFERRED",
     "회원권 양도가 있었던 계약입니다. 누가 납부했고 누구의 권리인지 확인되기 전에는 금액을 계산하지 않습니다."),
    ("prior_refund_received", "PRIOR_REFUND_RECEIVED",
     "이미 일부를 환급받았습니다. 기환급액을 반영한 잔액 계산은 하지 않으며, 받은 금액과 근거를 사업자에게 확인해야 합니다."),
    ("bundled_with_other_service", "BUNDLED_PRODUCT",
     "다른 상품·서비스와 묶어 결제했습니다. 결제액을 항목별로 나누는 기준은 정해져 있지 않아 금액을 계산하지 않습니다."),
)


# 사유별 메타: (사용자 행동으로 풀 수 있는가, 무엇이 바뀌면 다시 계산 가능한가)
# resolvable=False 는 사용자가 질문에 답해도 상태가 바뀌지 않는 사유다 → 질문(interrupt) 없이 결과로 종료한다.
REASON_META: dict[str, tuple[bool, str]] = {
    "YOGA_PILATES_REFERENCE_ONLY": (False, "해당 업종의 공식 기준이 확정·시행되어 규칙표가 교체되면 다시 계산할 수 있습니다."),
    "INDUSTRY_NOT_COVERED": (False, "이 규칙의 대상 업종(헬스장)으로 확인되면 다시 계산할 수 있습니다."),
    "SELLER_NOT_OPERATOR": (False, "사업자가 체육시설업자로 확인되면 다시 계산할 수 있습니다."),
    "INDUSTRY_UNKNOWN": (True, "업종(헬스장 여부)을 입력하면 다시 계산할 수 있습니다."),
    "SELLER_TYPE_UNCONFIRMED": (True, "사업자가 체육시설업자인지 확인하면 다시 계산할 수 있습니다."),
    "REASON_UNKNOWN": (True, "반환 사유(본인 사정 / 영업 계속 불가)를 확인하면 다시 계산할 수 있습니다."),
    "REASON_SELLER_FAULT_GENERAL": (True, "폐업·휴업 등 영업 계속 불가 여부가 증빙으로 확인되거나 본인 사정으로 확인되면 다시 계산할 수 있습니다."),
    "AGREEMENT_EXISTS": (False, "반환 조항이 없는 계약서·약관 전체가 확인되거나, 조항과 별표의 관계가 확인되면 다시 계산할 수 있습니다."),
    "AGREEMENT_DAY_COUNT_ONLY": (False, "일수 계산 방식 외에 반환금액 약정이 없다는 점이 확인되면 다시 계산할 수 있습니다."),
    "CONTRACT_NOT_SUBMITTED": (True, "계약서·약관 전체를 제출하면 다시 계산할 수 있습니다."),
    "CONTRACT_PAGES_INCOMPLETE": (True, "누락된 계약서·약관 페이지를 추가하거나 전 페이지 제출을 확인하면 다시 계산할 수 있습니다."),
    "PAGE_COUNT_CONFLICT": (True, "문서의 쪽 표기와 입력한 전체 쪽수가 일치하도록 누락된 쪽을 추가하거나 쪽수를 다시 확인하면 다시 계산할 수 있습니다."),
    "AGREEMENT_UNKNOWN": (True, "반환 조항 추출이 수행되면 다시 계산할 수 있습니다."),
    "AGREEMENT_ABSENCE_UNCONFIRMED": (True, "반환 조항이 없다는 점을 사용자가 확인하면 다시 계산할 수 있습니다."),
    "TERM_UNKNOWN": (True, "계약상 이용기간(시작일·종료일)을 확인하면 다시 계산할 수 있습니다."),
    "TERM_ONE_YEAR_OR_MORE": (False, "1년 이상 회원권에 대한 별표 적용 여부가 확인되면 다시 계산할 수 있습니다."),
    "DEPOSIT_IN_PAID_AMOUNT": (False, "결제 내역에서 보증금을 뺀 이용료를 확인하고, 금액과 보증금 제외 여부를 입력하면 다시 계산할 수 있습니다(입력값은 가정으로 표시됩니다)."),
    "MEMBERSHIP_PAUSED": (False, "정지 기간을 이용기간에서 어떻게 다루는지 확인되면 다시 계산할 수 있습니다."),
    "MEMBERSHIP_TRANSFERRED": (False, "양도 후 권리관계와 실제 납부자가 확인되면 다시 계산할 수 있습니다."),
    "PRIOR_REFUND_RECEIVED": (False, "기환급액을 반영하는 기준이 확인되면 다시 계산할 수 있습니다."),
    "BUNDLED_PRODUCT": (False, "결합상품의 항목별 결제액이 증빙으로 확인되면 다시 계산할 수 있습니다."),
    "VERSION_UNCONFIRMED": (True, "적용할 판본을 확인(수동 확인)하거나 판본 간 산식 차이가 없음이 확인되면 다시 계산할 수 있습니다."),
}


def _r(code: str, msg: str) -> Reason:
    resolvable, unblock = REASON_META.get(code, (True, ""))
    return Reason(code=code, message=msg, resolvable=resolvable, unblock=unblock)


def is_one_year_or_more(start: date, end: date) -> bool:
    """달력 기준: 이용기간 마지막날의 다음날이 (시작일 + 1년) 이후이면 1년 이상.
    TODO: 말일 산입 방식 등은 법적 해석 확인 필요."""
    return end + timedelta(days=1) >= start + relativedelta(years=1)


def check_applicability(f: ApplicabilityFacts, registry: Registry | None = None) -> ApplicabilityResult:
    registry = registry or get_registry()
    if f.industry not in (None, Industry.GYM):
        return ApplicabilityResult(
            status=Applicability.NOT_APPLICABLE,
            reasons=[_r("INDUSTRY_NOT_COVERED", "헬스장이 아닌 업종은 이 규칙의 대상이 아닙니다.")])

    reasons: list[Reason] = []
    notes: list[Reason] = []
    if f.industry is None:
        reasons.append(_r("INDUSTRY_UNKNOWN", "업종이 확인되지 않았습니다."))
    if f.seller_is_sports_facility_operator is None:
        reasons.append(_r("SELLER_TYPE_UNCONFIRMED", "사업자가 체육시설업자인지 확인이 필요합니다."))
    elif f.seller_is_sports_facility_operator is False:
        return ApplicabilityResult(
            status=Applicability.NOT_APPLICABLE,
            reasons=[_r("SELLER_NOT_OPERATOR", "사업자가 체육시설업자가 아닌 것으로 확인되었습니다.")])

    if f.return_reason is ReturnReason.UNKNOWN:
        reasons.append(_r("REASON_UNKNOWN", "반환 사유(본인 사정 / 영업 계속 불가)가 확인되지 않았습니다."))
    elif f.return_reason is ReturnReason.SELLER_FAULT_OTHER:
        reasons.append(_r("REASON_SELLER_FAULT_GENERAL",
                          "폐업·휴업 등 영업 계속 불가가 확인되지 않은 사업자 귀책 사유는 가목/나목 어느 쪽인지 확인이 필요합니다."))

    # 이 규칙이 계산하지 않는 계약 조건(사용자 진술). 해당하면 금액 대신 보류한다. 기본값(False)에서는 아무 사유도 추가하지 않는다.
    for field_name, code, message in SPECIAL_CONDITIONS:
        if getattr(f, field_name):
            reasons.append(_r(code, message))

    # 반환 약정: 부재는 (a)(b)(c) 모두 충족할 때만 인정
    rv = f.refund_terms_review
    absent = rv.refund_terms_absent
    contract_literal = False
    if absent is False and rv.found_clause_kind == "day_count_method_only":
        reasons.append(_r("AGREEMENT_DAY_COUNT_ONLY",
                          "계약서가 일수 계산 방식만 명시했습니다. 반환금액 약정인지 별표 적용 대상인지 확인이 필요합니다."))
    elif absent is False:
        contract_literal = rv.found_clause_kind == "refund_formula"
        reasons.append(_r("AGREEMENT_EXISTS", "계약서에서 반환사유·반환금액 관련 조항이 발견되어 별표와의 관계 확인이 필요합니다. 그 조항이 반환을 제한하는 내용이면 조항의 효력과 계속거래 관련 규정의 적용 여부도 추가로 확인이 필요합니다."))
    elif absent is None:
        if not rv.reviewed_pages:
            reasons.append(_r("CONTRACT_NOT_SUBMITTED",
                              "계약서·약관이 제출되지 않아 반환 약정 유무를 확인할 수 없습니다(약정 없음으로 보지 않음)."))
        elif rv.page_count_conflict():
            reasons.append(_r("PAGE_COUNT_CONFLICT",
                              "계약서의 쪽 표기가 서로 어긋나거나(총 쪽수가 다르거나 쪽 번호가 올린 순서와 다름) 입력한 전체 쪽수와 달라 "
                              "어느 쪽도 채택하지 않았습니다. 올린 순서와 누락된 쪽을 확인한 뒤 다시 올리거나 쪽수를 다시 확인해 주세요."))
        elif not rv.all_pages_reviewed():
            reasons.append(_r("CONTRACT_PAGES_INCOMPLETE",
                              "계약서·약관의 전체 페이지가 확인되지 않아 반환 약정 유무를 확인할 수 없습니다."))
        elif rv.extractor_found_refund_clause is None:
            reasons.append(_r("AGREEMENT_UNKNOWN", "반환 조항 추출이 아직 수행되지 않았습니다."))
        else:
            reasons.append(_r("AGREEMENT_ABSENCE_UNCONFIRMED",
                              "반환 조항이 발견되지 않았으나 사용자가 그 사실을 확인하지 않았습니다."))

    # 이용기간 1년 이상 (달력 기준)
    if f.usage_term_start is None or f.usage_term_end is None:
        reasons.append(_r("TERM_UNKNOWN", "계약상 이용기간이 확인되지 않아 1년 이상 여부를 알 수 없습니다."))
    elif is_one_year_or_more(f.usage_term_start, f.usage_term_end):
        reasons.append(_r("TERM_ONE_YEAR_OR_MORE",
                          "이용기간이 1년 이상이면 법상 일반이용자(1년 미만 이용 약정자)에 해당하는지 확인이 필요합니다."))

    # 판본 처리
    src = registry.latest("gym_annex3_2")
    old = registry.get("gym_annex3_2", src.supersedes) if src.supersedes else None
    if f.version_resolution is VersionResolution.AUTO_BY_DATE:
        if src.effective_from is None or old is None or old.effective_from is None:
            reasons.append(_r("VERSION_UNCONFIRMED",
                              "시행일이 확인되지 않아 날짜로 판본을 자동 결정할 수 없습니다(manual_confirmed 필요)."))
    elif f.version_resolution is VersionResolution.UNRESOLVED:
        if src.amount_impact == "none":
            notes.append(_r("VERSION_NOTE", "구판본 해당 가능성이 있으나 두 판본의 별표 본문이 같은 것으로 확인되었습니다"
                           "(법제처 연혁 원문 대조: 개정 표기와 조문 번호만 다름)."))
        else:
            reasons.append(_r("VERSION_UNCONFIRMED",
                              "최신 판본으로 계산하며, 구판본 해당 가능성 확인이 필요합니다(판본 간 산식 차이 미확인)."))

    status = Applicability.APPLICABLE if not reasons else Applicability.NEEDS_CONFIRMATION
    return ApplicabilityResult(status=status, reasons=reasons, notes=notes, contract_literal=contract_literal)
