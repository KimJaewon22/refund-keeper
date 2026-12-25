"""사업자 공제 검산. 금액 일치는 산식이 명시되었다는 근거로 쓰지 않는다."""
import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from refundkeeper.money import whole_won
from refundkeeper.rules.day_count import DayCountPolicy, elapsed_days
from refundkeeper.rules.applicability import Industry
from refundkeeper.rules.gym_annex3_2 import PeriodType
from refundkeeper.rules.promotion_days import (paid_days_when_total_includes_service,
                                               total_days_when_paid_excludes_service)
from refundkeeper.schemas.case import Case, DeductionItem
from refundkeeper.schemas.field import Evidence, FieldStatus
from refundkeeper.rules.promotion_plan import distinct_service_months


class Candidate(BaseModel):
    formula: str
    inputs: dict[str, str]
    amount: Decimal


class SellerCheck(BaseModel):
    status: Literal["confirmed", "hypothesis", "unreproducible", "not_checked"]
    detail: str
    amount: Decimal | None = None
    stated_formula: str | None = None
    reproduced: bool | None = None
    candidates: list[Candidate] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


# 사업자 답변의 산식 문구를 같은 형태로 비교한다. 띄어쓰기·마이너스 기호·'결제금액/결제액'·'이용료/이용금액' 표기 차이는 같은 산식으로 본다.
_SUPPORTED_FORMULA = re.compile(r"^결제(?:금액|액)[-]정상가(?:기준)?이용(?:료|금액)[-]위약금$")


def _is_supported_formula(text: str) -> bool:
    flat = re.sub(r"\s+", "", text).translate(str.maketrans("−–—", "---"))
    return _SUPPORTED_FORMULA.fullmatch(flat) is not None


CONTRACT_BASIS = ""   # 계약서의 총 이용일수를 그대로 쓴 경우. 이 경우에는 후보 inputs 에 기준 키를 붙이지 않는다(기존 출력 유지).
BASIS_KEY = "총 이용일수 기준"


def _total_day_bases(case: Case) -> dict[int, str]:
    """{총 이용일수: 기준 라벨}. 계약서 값은 항상 있고, 서비스 기간(개월)이 확인된 기간제는 두 반대 해석의 총일수를 더한다.
    사업자가 어느 쪽으로 계산했는지 모르므로 둘 다 후보로 시험한다(어느 쪽이 맞는지는 정하지 않는다)."""
    start, total = case.contract_start, case.contract_days
    bases = {total.value: CONTRACT_BASIS}
    stated = distinct_service_months(case.promotions, confirmed_only=True)   # 사용자 진술만으로는 대체 분모를 열지 않는다
    months = next(iter(stated)) if len(stated) == 1 else 0   # 값이 여러 개면 어느 것인지 모르므로 후보를 만들지 않는다
    if months and start.value is not None:
        without = paid_days_when_total_includes_service(start.value, total.value, months)
        with_service = total_days_when_paid_excludes_service(start.value, total.value, months)
        if without is not None:
            bases.setdefault(without, "서비스 기간을 뺀 것으로 가정")
        if with_service is not None:
            bases.setdefault(with_service, "서비스 기간을 더한 것으로 가정")
    return bases


def _usage_units(case: Case, period: PeriodType | None) -> set[tuple[int, int, str]]:
    if period is PeriodType.SESSIONS:
        used, total = case.used_sessions, case.contract_sessions
        if all(f.status is FieldStatus.CONFIRMED and f.value is not None for f in (used, total)):
            return {(used.value, total.value, CONTRACT_BASIS)}
    if period is PeriodType.TERM:
        start, total = case.contract_start, case.contract_days
        if all(f.status is FieldStatus.CONFIRMED and f.value is not None for f in (start, total)):
            return {
                (elapsed_days(start.value, stamp.value.date(), policy)
                 if stamp.value.date() >= start.value else 0, day_total, basis)
                for stamp in (case.termination_requested_at, case.termination_arrived_at)
                if stamp.status is FieldStatus.CONFIRMED and stamp.value is not None
                for policy in DayCountPolicy
                for day_total, basis in _total_day_bases(case).items()
            }
    return set()


def _search(case: Case, period: PeriodType | None, refund: Decimal, items: list[DeductionItem],
            deduction: Decimal | None) -> list[Candidate]:
    paid, normal = case.paid_amount, case.list_price
    if paid.status is not FieldStatus.CONFIRMED or paid.value is None or not 0 <= refund <= paid.value:
        return []
    fee = paid.value
    targets = {value for value in (sum((i.amount for i in items), Decimal(0)) if items else None, deduction)
               if value is not None}
    if targets and targets != {fee - refund}:
        return []
    usage_items, penalty_items, extras = [], [], []
    for item in items:
        if "이용료" in item.label:
            usage_items.append(item)
        elif "위약금" in item.label:
            penalty_items.append(item)
        else:
            extras.append(item)
    if len(usage_items) > 1 or len(penalty_items) > 1:
        return []
    extra = sum((i.amount for i in extras), Decimal(0))
    rates = {Decimal(0), Decimal("0.10")}  # 탐색 후보율이며 적용 판정과 무관
    for item in penalty_items:
        rate = re.search(r"\(\s*(\d{1,3}(?:\.\d+)?)\s*%\s*\)", item.label)
        if rate:
            rates = {Decimal(rate[1]) / 100}
    prices = {"결제액": fee}
    if normal.status is FieldStatus.CONFIRMED and normal.value is not None:
        prices["정상가"] = normal.value
    matches = []
    for used, total, basis in sorted(_usage_units(case, period)):
        if not 0 <= used <= total or total == 0:
            continue
        for name, base in prices.items():
            usage = base * used / total
            if usage_items:
                item = usage_items[0]
                stated_units = re.search(r"\((\d+)\s*[일회]\)", item.label)
                if (usage != item.amount or ("정상가" in item.label and name != "정상가")
                        or ("결제액" in item.label and name != "결제액")
                        or (stated_units and used != int(stated_units[1]))):
                    continue
            for penalty_name, penalty_base in prices.items():
                for rate in sorted(rates):
                    penalty = penalty_base * rate
                    if penalty_items and penalty != penalty_items[0].amount:
                        continue
                    amount = fee - usage - penalty - extra
                    if amount == refund:
                        inputs = {"결제액": str(whole_won(fee)), "이용료 기준액": str(whole_won(base)),
                                  "이용분": f"{used}/{total}", "이용료 공제": str(whole_won(usage)),
                                  "위약금률": f"{rate * 100:f}%", "위약금": str(whole_won(penalty)),
                                  "기타 공제": str(whole_won(extra))}
                        if basis != CONTRACT_BASIS:   # 서비스 기간을 반영한 대체 분모로 재현된 후보에만 기준을 밝힌다
                            inputs[BASIS_KEY] = basis
                        matches.append(Candidate(formula=f"결제액 − {name}×이용분 − {penalty_name}×후보율 − 기타 공제",
                                                 inputs=inputs, amount=amount))
    return matches


def check_seller(case: Case, period: PeriodType | None, industry: Industry | None = None) -> SellerCheck:
    """industry 가 헬스장이 아니면 헬스장 별표 3의2 방식(정상가 기준 일할) 후보를 찾지 않는다.
    다른 업종의 기준은 산식이 다르므로, 헬스장 산식과 금액이 맞는다는 이유로 사업자 산식이라고 표시하면 오해를 준다."""
    reply_ids = {d.doc_id for d in case.documents if d.kind == "seller_reply"}
    amount, formula, deduction = case.vendor_refund_amount, case.vendor_formula_text, case.seller_deductions
    sources = [e for field in (amount, formula, deduction) if field.status is FieldStatus.CONFIRMED
               for e in field.evidence if e.doc_id in reply_ids]
    stated = formula.value if formula.status is FieldStatus.CONFIRMED and any(
        e.doc_id in reply_ids for e in formula.evidence) else None
    refund = amount.value if amount.status is FieldStatus.CONFIRMED and any(
        e.doc_id in reply_ids for e in amount.evidence) else None
    total = deduction.value if deduction.status is FieldStatus.CONFIRMED and any(
        e.doc_id in reply_ids for e in deduction.evidence) else None
    items = [i for i in case.vendor_deduction_items if i.evidence and i.evidence.doc_id in reply_ids]
    sources.extend(i.evidence for i in items)
    if refund is None and total is not None and case.paid_amount.status is FieldStatus.CONFIRMED:
        paid = case.paid_amount.value
        target = paid - total if paid is not None else None
    else:
        target = refund
    if industry is not None and industry is not Industry.GYM:
        return SellerCheck(
            status="not_checked", amount=refund, stated_formula=stated, evidence=sources,
            detail="이 업종은 사업자 산식 검산을 제공하지 않습니다. 사업자가 안내한 금액과 공제 내역은 원문 그대로 보여 드리며, "
                   "어떤 산식으로 계산했는지는 사업자에게 확인해야 합니다.")
    matches = _search(case, period, target, items, total) if target is not None else []
    if stated:
        supported = _is_supported_formula(stated)
        compatible = [c for c in matches if c.formula.startswith("결제액 − 정상가")
                      and Decimal(c.inputs["기타 공제"]) == 0]
        reproduced = bool(compatible) if supported and target is not None else None
        return SellerCheck(status="confirmed",
                           detail=("사업자 답변에 산식이 명시되어 있습니다." if supported else
                                   "사업자 답변에 산식이 명시되어 있습니다. 이 도구가 해석하는 산식 형태가 아니라 금액 재현 여부는 확인하지 못했습니다."),
                           amount=refund, stated_formula=stated, reproduced=reproduced,
                           candidates=compatible if supported else [], evidence=sources)
    detail = ("확인된 공제 금액과 일치하는 산식 후보입니다." if matches else
              "제출된 증빙과 지원하는 산식 후보로 사업자 금액을 재현하기 어렵습니다.")
    if any(BASIS_KEY in c.inputs for c in matches):
        detail += " 일부 후보는 서비스 기간을 반영한 총 이용일수를 가정한 것이라, 어느 기준으로 계산했는지 사업자에게 확인이 필요합니다."
    return SellerCheck(status="hypothesis" if matches else "unreproducible", amount=refund, detail=detail,
                       reproduced=bool(matches), candidates=matches, evidence=sources)
