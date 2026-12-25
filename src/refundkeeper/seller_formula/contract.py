"""계약서에서 확인된 명시적 정액 반환 문구의 참고 결과."""
import re
from decimal import Decimal

from refundkeeper.schemas.case import Case
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.result import ResultKind, RuleResult


def contract_reference(case: Case, *, personal_cancellation: bool) -> RuleResult:
    result = RuleResult(rule_id="contract_literal", rule_version="1", kind=ResultKind.CONTRACT_LITERAL,
                        status="NEEDS_CONFIRMATION",
                        missing_facts=["이 사건에 적용할 계약 조항의 산식·공제액·적용 조건을 확인해야 합니다."])
    field = case.contract_refund_text
    contracts = {d.doc_id for d in case.documents if d.kind == "contract"}
    if field.status is not FieldStatus.CONFIRMED or not field.value or not personal_cancellation:
        return result
    match = re.fullmatch(r"회원 사정으로 중도해지 시 반환금액은 ([0-9,]+)원으로 한다\.?", field.value)
    if match and any(e.doc_id in contracts and e.bbox for e in field.evidence):
        amount = Decimal(match[1].replace(",", ""))
        return result.model_copy(update={"status": "OK", "missing_facts": [], "amount_exact": amount,
                                         "amount_rounded": amount, "formula": field.value,
                                         "inputs": {"계약서 명시 정액": str(amount)}})
    return result
