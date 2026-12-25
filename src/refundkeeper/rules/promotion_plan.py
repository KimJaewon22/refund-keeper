"""프로모션 → 계산 입력 계획(순수 함수, LLM 금지). 엔진은 프로모션을 모르므로 여기서 일수·금액 대안으로 바꿔 넘긴다.

원칙
- 공식 금액은 건드리지 않는다. 변형은 입력 하나만 바꾼 값이며 변형끼리 조합하지 않는다.
- 어느 해석이 맞는지는 정하지 않는다(TODO: 법령 해석 필요, 임의 결정 금지). 변형·안내는 note 로만 낸다.
- 증빙으로 확정(CONFIRMED)됐거나 사용자가 알려 준(USER_STATED) 프로모션만 쓴다. 후보(MISSING)는 쓰지 않는다.
- 설정값 효과: service_period_denominator 만 헤드라인 분모를 고른다. gift_deduction·payback_treatment 는
  변형을 보여줄지만 정한다('disallow'/'ignore' 이면 숨김). 헤드라인 금액은 바꾸지 않는다.
"""
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from refundkeeper.rules.promotion_days import (
    CONVENTION_NOTE, paid_days_when_total_includes_service, total_days_when_paid_excludes_service,
)
from refundkeeper.schemas.field import FieldStatus
from refundkeeper.schemas.promotion import Promotion, PromotionType as T

_USABLE = {FieldStatus.CONFIRMED, FieldStatus.USER_STATED}


class PromotionPlan(BaseModel):
    total_days_alternatives: dict[str, int] = Field(default_factory=dict)  # 엔진에 넘길 대체 총 이용일수
    headline_total_days: int | None = None        # 설정이 분모를 골랐을 때만(공식 금액이 이 값을 쓴다)
    headline_user_stated: bool = False            # 헤드라인이 사용자 진술에 기대면 가정 입력으로 표시해야 한다
    fee_alternatives: dict[str, Decimal] = Field(default_factory=dict)   # 대체 결제액(페이백 차감)
    gift_value: Decimal | None = None             # 사은품 가치 합계(공제했을 때의 변형 계산용)
    notes: list[str] = Field(default_factory=list)
    recompute_conditions: list[str] = Field(default_factory=list)


def _single_amount(promos: list[Promotion]) -> tuple[Decimal | None, str]:
    """같은 종류 혜택들의 금액 하나. 같은 값이 여러 번 적힌 것은 같은 혜택의 중복 표기로 보아 한 번만 센다.
    금액이 빠진 항목이 있거나 서로 다른 값이 있으면 합치지 않고 이유를 돌려준다(부분 합계·이중 공제 방지).
    반환: (금액 또는 None, 'ok' | 'missing'(금액 없음) | 'partial'(일부만 금액) | 'conflict'(값이 여럿))."""
    values = {p.amount for p in promos if p.amount is not None}
    if not values:
        return None, "missing"
    if any(p.amount is None for p in promos):
        return None, "partial"
    if len(values) > 1:
        return None, "conflict"
    return next(iter(values)), "ok"


_WHY = {"missing": "금액이 확인되지 않아", "partial": "일부 항목의 금액이 확인되지 않아",
        "conflict": "금액이 서로 다르게 적혀 같은 혜택의 중복인지 별개인지 알 수 없어"}


def distinct_service_months(promos: list[Promotion], *, confirmed_only: bool = False) -> set[int]:
    """서비스 기간 개월 수의 서로 다른 값. 같은 값이 여러 번 적힌 것은 같은 혜택의 중복 표기로 보아 한 번만 센다.
    confirmed_only 이면 문서로 확인된 값만 쓴다(사용자 진술은 증빙이 아니다)."""
    allowed = {FieldStatus.CONFIRMED} if confirmed_only else _USABLE
    return {int(p.months) for p in promos if p.type is T.SERVICE_PERIOD and p.months and p.status in allowed}


def plan_promotions(promotions: list[Promotion], *, is_term: bool, start: date | None, total_days: int | None,
                    includes_service: bool | None, fee: Decimal | None, service_denominator: str = "unresolved",
                    gift_deduction: str = "unresolved", payback_treatment: str = "unresolved") -> PromotionPlan:
    plan = PromotionPlan()
    usable = [p for p in promotions if p.status in _USABLE]
    by_type = {t: [p for p in usable if p.type is t] for t in T}

    # 서비스 기간: 총 이용일수가 서비스 기간을 포함하는지(문서의 사실)에 따라 반대 해석의 총일수를 변형으로 만든다.
    service = [p for p in by_type[T.SERVICE_PERIOD] if p.months]
    stated = distinct_service_months(service)
    if len(stated) > 1:   # 같은 계약의 서비스 기간이 서로 다른 값으로 적혀 있으면 더하지 않고 확인을 요청한다(중복 합산 방지)
        plan.notes.append(f"서비스 기간이 {', '.join(f'{m}개월' for m in sorted(stated))}로 서로 다르게 적혀 있어 "
                          "기간 해석별 금액을 계산하지 않았습니다.")
        plan.recompute_conditions.append("서비스 기간이 몇 개월인지 확인하면 기간 해석별 금액을 함께 표시할 수 있습니다.")
    elif service:
        months = stated.pop()
        if not is_term or start is None or total_days is None:
            plan.notes.append(f"서비스 기간 {months}개월이 있으나 기간제 계약의 이용 시작일·총 이용일수를 확인할 수 없어 "
                              "기간 해석별 금액을 계산하지 않았습니다.")
        elif includes_service is None:
            plan.notes.append(f"서비스 기간 {months}개월이 있으나 계약서의 총 이용일수({total_days}일)에 서비스 기간이 "
                              "포함되는지 확인되지 않아 기간 해석별 금액을 계산하지 않았습니다.")
            plan.recompute_conditions.append("계약서의 총 이용일수에 서비스 기간이 포함되는지 확인하면 기간 해석별 금액을 함께 표시할 수 있습니다.")
        else:
            if includes_service:
                other, official_label, other_label = (
                    paid_days_when_total_includes_service(start, total_days, months), "with_service", "paid_only")
            else:
                other, official_label, other_label = (
                    total_days_when_paid_excludes_service(start, total_days, months), "paid_only", "with_service")
            if other is None:
                plan.notes.append(f"서비스 기간 {months}개월을 반영한 반대 해석의 총 이용일수를 계산할 수 없어 변형을 만들지 않았습니다.")
            else:
                basis = "포함하는" if includes_service else "포함하지 않는"
                chosen = service_denominator if service_denominator in ("paid_only", "with_service") else None
                if chosen and chosen != official_label:
                    plan.headline_total_days = other
                    plan.headline_user_stated = any(p.status is FieldStatus.USER_STATED for p in service)
                    plan.total_days_alternatives[official_label] = total_days
                    plan.notes.append(f"설정(service_period_denominator={chosen})에 따라 총 이용일수 {other}일을 분모로 계산했습니다. "
                                      f"계약서 값 {total_days}일을 쓰면 {official_label} 기준 변형이 됩니다. {CONVENTION_NOTE}.")
                else:
                    plan.total_days_alternatives[other_label] = other
                    plan.notes.append(f"서비스 기간 {months}개월: 계약서 총 이용일수 {total_days}일은 서비스 기간을 {basis} 것으로 보아 "
                                      f"공식 금액에 반영했습니다. 반대로 보면({other_label}) 총 이용일수는 {other}일입니다. "
                                      f"{CONVENTION_NOTE}. 어느 쪽이 맞는지는 확인이 필요합니다.")
    elif by_type[T.SERVICE_PERIOD]:
        plan.notes.append("서비스 기간이 있으나 개월 수가 확인되지 않아 계산에 반영하지 않았습니다.")

    # 페이백·캐시백: 실질 결제액으로 볼지는 확인이 필요하다. 결제액에서 뺀 경우만 단일 입력 변형으로 보여준다.
    paybacks = by_type[T.PAYBACK]
    if paybacks:
        amount, why = _single_amount(paybacks)
        if amount is None:
            plan.notes.append(f"페이백·캐시백이 있으나 {_WHY[why]} 계산에 반영하지 않았습니다.")
        elif payback_treatment != "ignore" and fee is not None and Decimal(0) < amount <= fee:
            plan.fee_alternatives["payback_deducted"] = fee - amount
            plan.notes.append(f"페이백·캐시백 {amount}원: 실질 결제액으로 볼지는 확인이 필요해, 결제액에서 뺀 경우의 금액을 "
                              "변형(payback_deducted)으로 함께 표시했습니다. 공식 금액은 영수증 결제액 기준입니다.")

    # 사은품: 사업자가 가치를 공제하려 할 수 있다. 공제 가능 여부는 확인이 필요해 공제하지 않은 금액을 공식 값으로 둔다.
    gifts = by_type[T.GIFT]
    if gifts:
        value, why = _single_amount(gifts)
        if value is None:
            plan.notes.append(f"사은품이 있으나 {_WHY[why]} 계산에 반영하지 않았습니다. 사업자가 공제를 주장하면 금액 근거를 요청하세요.")
        elif gift_deduction != "disallow":
            plan.gift_value = value
            plan.notes.append(f"사은품 {value}원: 환불액에서 공제할 수 있는지는 확인이 필요해 공제하지 않은 금액을 공식 값으로 두고, "
                              "공제했을 때의 금액을 변형(gift_value_deducted)으로 표시했습니다.")

    for p in by_type[T.FREE_SERVICE]:
        what = f"{p.sessions}회" if p.sessions else (f"{p.amount}원" if p.amount else "수량 미확인")
        plan.notes.append(f"무료 서비스({what}): 환불액 산식에 반영하는 방법이 확인되지 않아 계산에 넣지 않았습니다.")
    if by_type[T.LIST_PRICE_DISCOUNT]:
        plan.notes.append("정상가 대비 할인이 있습니다. 공식 금액은 실제 결제액 기준입니다. 사업자가 정상가를 기준으로 공제했다면 "
                          "사업자 공제 검산에서 따로 비교합니다.")
    if any(p.type is T.NONREFUNDABLE_CLAUSE for p in promotions):
        plan.notes.append("계약서에 '환불 불가' 취지의 문구가 있습니다. 문구의 효력은 판단하지 않았고 계산에도 반영하지 않았습니다.")
    return plan
