"""저장·다운로드 전에 초안을 독립적으로 확인한다."""
import re
from datetime import date

from refundkeeper.drafts.promotion_lines import LABEL as PROMOTION_LABEL
from refundkeeper.drafts.promotion_lines import REQUEST as PROMOTION_REQUEST
from refundkeeper.drafts.promotion_lines import promotion_fact_lines
from refundkeeper.drafts.refs import evidence_refs, rule_ref
from refundkeeper.drafts.render import DISCLOSURE, variant_lines
from refundkeeper.schemas.case import Case
from refundkeeper.schemas.draft import Draft, DraftFinding, DraftKind, DraftReview, expected_draft_kinds
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.result import ResultKind, RuleResult
from refundkeeper.seller_formula.check import SellerCheck

PLACEHOLDER = re.compile(r"\b(?:TODO|TBD)\b|\{\{[^}]*\}\}|\[(?:수동\s*검토\s*필요|확인\s*후\s*입력)\]", re.I)
FORBIDDEN = re.compile(r"위법|무효|승소|2025\s*누\s*6423|소송\s*대리|변호사\s*대체|대신\s*(?:발송|제출)")
MONEY = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:(?:만|천|백)\s*)?원")
AMOUNT_LABELS = ("증빙상 결제액", "사업자 안내액", "계약서 문구 적용 참고값",
                 "현재 가정으로 계산한 금액", "별표 3의2 검산액", "검산 산식", PROMOTION_LABEL)
DATE_LABELS = ("해지 요청 일시", "해지 도달 자료의 일시", "계산에 사용한 날짜 기준", "가능하면")


def review_drafts(drafts: list[Draft], *, case: Case, version: int, result: RuleResult,
                  seller: SellerCheck, contract: RuleResult, reply_date: date | None = None,
                  certified_mail: bool = False, consultation_guided: bool = False, industry=None) -> DraftReview:
    findings = []
    wanted = expected_draft_kinds(certified_mail=certified_mail, consultation_guided=consultation_guided)
    present = [item.kind for item in drafts]
    if len(present) != len(set(present)) or not wanted <= set(present):
        findings.append(DraftFinding(code="DOCUMENTS_INCOMPLETE",
                                     message="판매자 요청문과 1372 상담 요약, 그리고 요청한 문서가 각각 필요합니다."))
    if set(present) - wanted:  # 상담 안내가 확인되지 않았는데 피해구제 자료가 있거나, 요청하지 않은 문서가 있는 경우
        findings.append(DraftFinding(
            code="UNREQUESTED_DOCUMENT",
            message="상담 안내 또는 선택이 확인되지 않은 문서가 포함되어 있습니다(피해구제 준비 자료는 상담 안내를 받은 사건에 한합니다)."))

    expected_lines = set()
    expected_dates = set()
    paid = case.paid_amount
    if paid.status is FieldStatus.CONFIRMED and paid.value is not None and paid.evidence:
        refs = evidence_refs(case, paid.evidence)
        expected_lines.add(f"- 증빙상 결제액 {paid.value:,}원 ({refs})")
    if seller.amount is not None:
        expected_lines.add(f"- 사업자 안내액 {seller.amount:,}원")
    if contract.status == "OK" and contract.amount_exact is not None:
        expected_lines.add(f"- 계약서 문구 적용 참고값 {contract.amount_exact:,}원")
    promotion_lines = promotion_fact_lines(case)   # case 에서 다시 만든 가입 혜택 줄: 초안의 줄과 정확히 같아야 한다
    expected_lines.update(promotion_lines)
    for label, field in (
        ("해지 요청 일시", case.termination_requested_at), ("해지 도달 자료의 일시", case.termination_arrived_at)
    ):
        if field.status is FieldStatus.CONFIRMED and field.value is not None and field.evidence:
            refs = evidence_refs(case, field.evidence)
            expected_dates.add(f"- {label} {field.value} ({refs})")
    if (result.status == "OK" and result.amount_rounded is not None and
            result.kind in {ResultKind.OFFICIAL_APPLICABLE, ResultKind.ASSUMPTION_BASED}):
        label = ("현재 가정으로 계산한 금액" if result.kind is ResultKind.ASSUMPTION_BASED
                 else "별표 3의2 검산액")
        expected_lines.add(f"- {label} {result.amount_rounded:,}원 ({rule_ref(result)})")
        expected_lines.add(f"- 검산 산식 {result.formula}")
        if seller.amount is not None:
            expected_lines.add(f"- {label}에서 사업자 안내액을 뺀 금액 {result.amount_rounded - seller.amount:,}원")
        basis = {"requested_at": "해지 요청일", "arrived_at": "해지 도달일"}.get(result.date_basis)
        if basis:
            expected_dates.add(f"- 계산에 사용한 날짜 기준 {basis}. 기준 확정 여부는 확인이 필요합니다.")
        # 산정 기준에 따라 달라지는 금액 병기 줄(안내 문장은 금액이 아니라 비교 대상이 아니다)
        expected_lines.update(line for line in variant_lines(result) if MONEY.search(line))

    for item in drafts:
        lines = [line.strip() for line in item.body.splitlines()]
        money_lines = {line for line in lines if MONEY.search(line)
                       or line.lstrip("- ").startswith(AMOUNT_LABELS)}
        dates = {line for line in lines if line.lstrip("- ").startswith(DATE_LABELS)}
        dates_for_kind = set(expected_dates)
        if reply_date and item.kind in {DraftKind.SELLER_REQUEST, DraftKind.CERTIFIED_MAIL}:
            dates_for_kind.add(f"가능하면 {reply_date}까지 회신 부탁드립니다.")
        checks = (
            ("VERSION_MISMATCH", item.case_id == case.case_id and item.case_version == version,
             "초안의 사건 또는 버전이 현재 증빙과 다릅니다."),
            ("DISCLOSURE_MISSING", item.ai_disclosure and DISCLOSURE in lines, "AI 사용 고지가 빠졌습니다."),
            ("PLACEHOLDER", not PLACEHOLDER.search(item.body), "초안에 미완성 문구가 남아 있습니다."),
            ("UNSUPPORTED_LANGUAGE", not FORBIDDEN.search(item.body), "초안에 지원 범위를 벗어나는 표현이 있습니다."),
            ("AMOUNT_MISMATCH", money_lines == expected_lines, "초안의 금액·산식 또는 가정 표시가 검증 결과와 다릅니다."),
            ("PROMOTION_REQUEST_MISSING",
             not promotion_lines or item.kind not in {DraftKind.SELLER_REQUEST, DraftKind.CERTIFIED_MAIL}
             or PROMOTION_REQUEST in lines,
             "가입 혜택이 있는 사건의 사업자 대상 문서에는 혜택 반영 방식을 알려 달라는 요청이 있어야 합니다."),
            ("DATE_MISMATCH", dates == dates_for_kind, "초안의 날짜나 날짜 기준이 확인된 사건 정보와 다릅니다."),
        )
        findings.extend(DraftFinding(code=code, message=message, kind=item.kind)
                        for code, passed, message in checks if not passed)
    return DraftReview(findings=findings)
