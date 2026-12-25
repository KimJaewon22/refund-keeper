"""검증을 마친 사건 상태를 요청문과 1372 상담 요약으로 옮긴다."""
from datetime import date

from refundkeeper.drafts.promotion_lines import REQUEST, one_year_lines, promotion_fact_lines
from refundkeeper.drafts.refs import DOC_LABELS, evidence_refs, rule_ref
from refundkeeper.schemas.case import Case
from refundkeeper.schemas.draft import Draft, DraftKind, expected_draft_kinds
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.result import ResultKind, RuleResult
from refundkeeper.seller_formula.check import SellerCheck

DISCLOSURE = "AI 보조로 작성한 초안입니다. 내용을 검토한 뒤 직접 전달해 주세요."






POLICY_LABELS = {"inclusive_end": "해지일을 이용일수에 포함하는 기준", "exclusive_end": "해지일을 이용일수에서 제외하는 기준"}
BASIS_LABELS = {"requested_at": "해지 요청일을 기준으로 한 경우", "arrived_at": "해지 도달일을 기준으로 한 경우"}


def _won(value) -> str:
    return f"{format(value.normalize(), ',f')}원"


def variant_lines(result: RuleResult) -> list[str]:
    """기준(일수 산정·날짜)에 따라 달라지는 금액을 병기한다. 어느 기준이 맞는지는 정하지 않고, 금액은 원 미만 처리 전 값이다.
    값이 하나뿐이거나 모두 같으면 아무것도 더하지 않는다. 대표 금액은 바꾸지 않는다."""
    lines: list[str] = []
    for variants, labels in ((result.policy_variants, POLICY_LABELS), (result.date_basis_variants, BASIS_LABELS)):
        if len(set(variants.values())) > 1:
            lines.extend(f"- {labels.get(key, key)} {_won(value)} (원 미만 처리 전)" for key, value in variants.items())
    if lines:
        lines.insert(0, "- 아래 금액은 산정 기준에 따라 달라지는 값이며, 어느 기준이 맞는지는 확인이 필요합니다.")
    return lines


HOLD_REQUESTS = {
    "paid_amount": "회원권 결제액을 확인할 영수증과 해당 거래의 승인·취소 내역을 보내 주시기 바랍니다.",
    "contract_start": "회원권의 이용 시작일을 확인할 계약서와 첫 이용 기록을 보내 주시기 바랍니다.",
    "contract_end": "계약 종료일과 총 이용일수가 함께 표시된 계약서를 보내 주시기 바랍니다.",
    "period_type": "이용기간 또는 총 이용횟수가 명시된 계약서를 보내 주시기 바랍니다.",
    "used_sessions": "이미 이용한 횟수를 확인할 출석 기록을 보내 주시기 바랍니다.",
    "termination_requested_at": "해지 요청과 접수를 확인할 수 있는 일시 및 기록을 보내 주시기 바랍니다.",
    "DEPOSIT_IN_PAID_AMOUNT": "보증금과 회원권 이용료가 각각 표시된 결제 내역을 보내 주시기 바랍니다.",
    "MEMBERSHIP_PAUSED": "일시정지 시작일·종료일과 계약기간 변경 내역을 보내 주시기 바랍니다.",
    "MEMBERSHIP_TRANSFERRED": "회원권 양도 기록과 실제 납부자를 확인할 결제 자료를 보내 주시기 바랍니다.",
    "PRIOR_REFUND_RECEIVED": "이전에 환급한 금액, 일시 및 해당 거래의 환급 내역을 보내 주시기 바랍니다.",
    "BUNDLED_PRODUCT": "회원권과 결합상품의 항목별 결제액 및 공제 내역을 보내 주시기 바랍니다.",
    "CONTRACT_NOT_SUBMITTED": "계약서와 적용 약관 전 페이지를 보내 주시기 바랍니다.",
    "CONTRACT_PAGES_INCOMPLETE": "누락된 계약서·약관 페이지를 보내 주시기 바랍니다.",
    "AGREEMENT_EXISTS": "환급에 적용한 계약 조항의 전문과 그 조항에 따른 산정 내역을 보내 주시기 바랍니다.",
}


def make_drafts(case: Case, version: int, result: RuleResult, seller: SellerCheck,
                contract: RuleResult, reply_date: date | None, *, certified_mail: bool = False,
                consultation_guided: bool = False, industry=None, hold_reasons: tuple[str, ...] = ()) -> list[Draft]:
    facts = []
    for label, field in (
        ("증빙상 결제액", case.paid_amount),
        ("해지 요청 일시", case.termination_requested_at),
        ("해지 도달 자료의 일시", case.termination_arrived_at),
    ):
        if field.status is FieldStatus.CONFIRMED and field.value is not None and field.evidence:
            positions = evidence_refs(case, field.evidence)
            value = f"{field.value:,}원" if label == "증빙상 결제액" else str(field.value)
            facts.append(f"- {label} {value} ({positions})")
    if seller.amount is not None:
        facts.append(f"- 사업자 안내액 {seller.amount:,}원")
    promotion_lines = promotion_fact_lines(case)   # 가입 혜택(확정·사용자 진술만). 없으면 아무것도 더하지 않는다
    has_promotions = bool(promotion_lines)
    facts.extend(promotion_lines)
    comparison = []
    hold_requests = [HOLD_REQUESTS[reason] for reason in dict.fromkeys(hold_reasons) if reason in HOLD_REQUESTS]
    if contract.status == "OK" and contract.amount_exact is not None:
        comparison.append(f"- 계약서 문구 적용 참고값 {contract.amount_exact:,}원")
    if result.status == "OK" and result.amount_rounded is not None:
        label = ("현재 가정으로 계산한 금액" if result.kind is ResultKind.ASSUMPTION_BASED
                 else "별표 3의2 검산액")
        comparison.append(f"- {label} {result.amount_rounded:,}원 ({rule_ref(result)})")
        comparison.append(f"- 검산 산식 {result.formula}")
        if seller.amount is not None:
            gap = result.amount_rounded - seller.amount
            comparison.append(f"- {label}에서 사업자 안내액을 뺀 금액 {gap:,}원")
        basis = {"requested_at": "해지 요청일", "arrived_at": "해지 도달일"}.get(result.date_basis)
        if basis:
            comparison.append(f"- 계산에 사용한 날짜 기준 {basis}. 기준 확정 여부는 확인이 필요합니다.")
        comparison.extend(variant_lines(result))
    else:
        comparison.append("- 공식 기준 검산을 위해 적용 요건 또는 증빙을 확인해야 합니다.")
        comparison.extend(one_year_lines(result, has_promotions))
    seller_lines = [
        "회원권 중도해지 환급 산정 내역 확인 요청",
        "",
        ("안녕하세요. 중도해지 환급 안내를 받아 아래 자료를 대조했습니다." if seller.amount is not None
         else "안녕하세요. 회원권 중도해지 시 환급 금액과 산정 내역을 확인하고 싶습니다."),
        *facts,
        *comparison,
        "",
        "적용 단가(정상가 또는 실제 결제액), 이용일수·횟수, 위약금, 기타 공제 항목별 금액과 "
        "근거가 된 계약 조항 및 해지 접수 일시를 알려주시기 바랍니다.",
        *([REQUEST] if has_promotions else []),
        *hold_requests,
    ]
    if reply_date:
        seller_lines.append(f"가능하면 {reply_date}까지 회신 부탁드립니다.")
    consult_lines = [
        "1372 소비자상담용 사건 요약",
        f"사건 기록 버전 {version}",
        "",
        "결제 및 해지 경과",
        *facts,
        "",
        "환급 산정 비교",
        *comparison,
        "",
        "확인할 사항",
        *[f"- {condition}" for condition in result.recompute_conditions],
        "- 어떤 산정 기준과 증빙을 확인해야 하는지 상담을 요청합니다.",
    ]
    bodies = {DraftKind.SELLER_REQUEST: seller_lines, DraftKind.CONSULT_SUMMARY_1372: consult_lines}
    if certified_mail:
        bodies[DraftKind.CERTIFIED_MAIL] = [
            "내용증명 문안(선택)",
            "※ 발송 여부와 방법은 사용자가 정합니다. 이 문안은 사실관계와 계산 결과를 정리한 안이며 법적 판단이 아닙니다.",
            "",
            "제목: 회원권 중도해지 환급 산정 내역 확인 요청",
            *facts,
            *comparison,
            "",
            "위 내용을 확인하시고 적용 단가(정상가 또는 실제 결제액), 이용일수·횟수, 위약금, 기타 공제 항목별 금액과 "
            "근거가 된 계약 조항 및 해지 접수 일시를 서면으로 회신해 주시기 바랍니다.",
            *([REQUEST] if has_promotions else []),
            *hold_requests,
            *([f"가능하면 {reply_date}까지 회신 부탁드립니다."] if reply_date else []),
        ]
    if consultation_guided:
        bodies[DraftKind.KCA_RELIEF_PREP] = [
            "한국소비자원 온라인 피해구제 신청 준비 자료",
            "※ 상담에서 피해구제 신청 안내를 받은 사건에 한해 작성합니다. 신청서 작성과 제출은 사용자가 직접 하며, "
            "이 자료는 신청을 대신하지 않고 결과를 보장하지 않습니다.",
            f"사건 기록 버전 {version}",
            "",
            "결제 및 해지 경과",
            *facts,
            "",
            "환급 산정 비교",
            *comparison,
            "",
            "정리해 둔 증빙 종류",
            *[f"- {DOC_LABELS.get(doc.kind, '기타 자료')}" for doc in case.documents],
            "",
            "확인할 사항",
            *[f"- {condition}" for condition in result.recompute_conditions],
            "- 상담에서 안내받은 제출 서류와 이 자료의 내용이 맞는지 확인합니다.",
        ]
    assert set(bodies) == expected_draft_kinds(certified_mail=certified_mail, consultation_guided=consultation_guided)
    return [Draft(kind=kind, case_id=case.case_id, case_version=version,
                  body="\n".join([*lines, "", DISCLOSURE, ""])) for kind, lines in bodies.items()]
