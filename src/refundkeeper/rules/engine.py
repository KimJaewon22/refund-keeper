"""적용 요건 판정 → 계산 연결. 판정이 APPLICABLE 일 때만 official_applicable 값을 낸다."""
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from refundkeeper.config import Settings
from refundkeeper.rules.applicability import ApplicabilityFacts, ReturnReason, check_applicability
from refundkeeper.rules.day_count import DayCountPolicy, elapsed_days, resolve_policy
from refundkeeper.rules.gym_annex3_2 import (RULE_ID, AnnexInputs, Clause, PeriodType,
                                              calculate_annex3_2)
from refundkeeper.rules.registry import get_registry
from refundkeeper.schemas.result import Applicability, ApplicabilityResult, ResultKind, RuleResult


class CalcFacts(BaseModel):
    """계산 입력(확정된 사실). 날짜에서 일수로의 변환은 엔진이 day_count_policy 로 한다."""
    fee: Decimal = Field(ge=0)
    period_type: PeriodType
    reason_date: date | None = None        # 계산에 쓰는 반환사유 발생일(요청일 또는 도달일). TODO: 법적 기준 미정
    date_basis: str | None = None          # reason_date 가 어느 기준인가: requested_at | arrived_at
    # 다른 기준으로 셌을 때의 금액을 함께 보여주기 위한 후보 날짜 {기준: 날짜}
    reason_date_alternatives: dict[str, date] = Field(default_factory=dict)
    usage_start_date: date | None = None   # 이용개시일(기간제)
    total_days: int | None = None          # 계약상 총 이용일수(기간제)
    # 프로모션 변형용: {라벨: 대체 총 이용일수}. 엔진은 프로모션을 모르고, 호출자가 일수로 바꿔 넘긴다.
    total_days_alternatives: dict[str, int] = Field(default_factory=dict)
    used_sessions: int | None = None
    total_sessions: int | None = None
    first_use_date: date | None = None     # 횟수제 이용개시일 = 이용을 시작하는 첫날(별표 비고 1)


_FIELD_LABELS = {  # 사용자에게 보이는 문구용 이름(법 규칙·산식과 무관)
    "used_sessions": "이용 횟수", "total_sessions": "총 횟수",
    "elapsed_days": "경과일수", "total_days": "총 이용일수",
}


def _inconsistent_input_message(error: ValueError) -> str:
    """계산 입력 검증 실패를 사용자 문구로 바꾼다. 검증 라이브러리 오류 전문·내부 필드명은 노출하지 않는다."""
    errors = error.errors() if hasattr(error, "errors") else []
    texts = [str(item.get("msg", "")).removeprefix("Value error, ") for item in errors] or [str(error)]
    detail = "; ".join(t for t in texts if t)
    for name, label in _FIELD_LABELS.items():
        detail = detail.replace(name, label)
    return f"계산 입력이 서로 맞지 않아 금액을 계산하지 않았습니다({detail})."


def _annex_inputs(c: CalcFacts, clause: Clause, policy: DayCountPolicy) -> AnnexInputs:
    if c.period_type is PeriodType.SESSIONS:
        # 횟수제의 이용개시일은 "이용을 시작하는 첫날"이다. 첫 이용일이 있고 반환사유 발생일이 그날 이후면 개시 후,
        # 첫 이용일이 없으면 이용한 횟수가 있는지로 판단한다(0회면 개시 전 산식과 금액이 같다).
        used = c.used_sessions or 0
        if c.first_use_date and c.reason_date and c.first_use_date > c.reason_date and used > 0:
            raise ValueError("이용 횟수가 있는데 첫 이용일이 반환사유 발생일보다 늦습니다")
        # TODO(질문): 이용개시일 당일에 사유가 발생하면 '개시 후'로 본다(기간제와 같은 임시 처리).
        by_date = bool(c.first_use_date and c.reason_date and c.reason_date >= c.first_use_date)
        started = used > 0 or by_date
        if not started:
            return AnnexInputs(fee=c.fee, clause=clause, started=False)
        if c.used_sessions is None:
            raise ValueError("횟수제 개시 후에는 이용 횟수(used_sessions)가 필요합니다")
        return AnnexInputs(fee=c.fee, clause=clause, started=True, period_type=c.period_type,
                           used_sessions=c.used_sessions, total_sessions=c.total_sessions)
    if c.reason_date is None or c.usage_start_date is None:
        raise ValueError("기간제는 reason_date, usage_start_date 필요")
    # TODO(질문): 이용개시일 당일에 사유가 발생하면 '개시 전'인지 '이후'인지. 임시로 당일은 이후로 본다.
    started = c.reason_date >= c.usage_start_date
    if not started:
        return AnnexInputs(fee=c.fee, clause=clause, started=False)
    return AnnexInputs(fee=c.fee, clause=clause, started=True, period_type=c.period_type,
                       elapsed_days=elapsed_days(c.usage_start_date, c.reason_date, policy),
                       total_days=c.total_days)


_REFERENCE_CLAUSE = {ReturnReason.PERSONAL: Clause.GA,                  # 회원 책임
                     ReturnReason.BUSINESS_DISCONTINUED: Clause.NA,     # 사업자 책임(폐업·휴업)
                     ReturnReason.SELLER_FAULT_OTHER: Clause.NA}        # 사업자 책임(그 밖의 사유)


def evaluate_gym_refund(facts: ApplicabilityFacts, calc: CalcFacts, settings: Settings | None = None,
                        contract_day_policy: DayCountPolicy | None = None
                        ) -> tuple[ApplicabilityResult, RuleResult]:
    settings = settings or Settings()
    src = get_registry().latest(RULE_ID)
    app = check_applicability(facts)

    if app.status is not Applicability.APPLICABLE:
        kind = (ResultKind.REFERENCE_ONLY if app.reference_only else
                ResultKind.CONTRACT_LITERAL if app.contract_literal else ResultKind.OFFICIAL_APPLICABLE)
        res = RuleResult(
            rule_id=RULE_ID, rule_version=src.version, kind=kind,
            status="NOT_APPLICABLE" if app.status is Applicability.NOT_APPLICABLE else "NEEDS_CONFIRMATION",
            missing_facts=[r.message for r in app.reasons])
        res.recompute_conditions = app.unblock_conditions()
        res.notes.extend(n.message for n in app.notes)
        if app.contract_literal:
            res.notes.append("계약서 문구 적용 참고값은 별도 항목에서 확인할 수 있습니다.")
        return app, res

    clause = Clause.GA if facts.return_reason is ReturnReason.PERSONAL else Clause.NA
    policy, source = resolve_policy(DayCountPolicy(settings.day_count_policy), contract_day_policy)
    kw = dict(rounding=settings.rounding(), rounding_mode_name=settings.rounding_mode,
              rule_version=src.version, kind=ResultKind.OFFICIAL_APPLICABLE)
    try:
        res = calculate_annex3_2(_annex_inputs(calc, clause, policy), **kw)
    except ValueError as e:
        res = RuleResult(rule_id=RULE_ID, rule_version=src.version, kind=ResultKind.OFFICIAL_APPLICABLE,
                         status="NEEDS_CONFIRMATION", clause=clause.value,
                         missing_facts=[_inconsistent_input_message(e)])
        res.recompute_conditions = ["계약서·영수증·이용 기록에서 해당 값을 확인해 바로잡으면 다시 계산할 수 있습니다."]
        return app, res
    res.day_count_policy, res.day_count_source = policy.value, source

    # 정책별 금액 차이: 어느 방식이 맞는지 정하지 않고 모든 정책의 값을 함께 보여준다.
    if calc.period_type is PeriodType.TERM:
        for p in DayCountPolicy:
            try:
                res.policy_variants[p.value] = calculate_annex3_2(_annex_inputs(calc, clause, p), **kw).amount_exact
            except ValueError:
                pass  # 해당 정책에서는 입력이 일관되지 않음(예: 경과일수가 총일수 초과) — 변형 생략
        if len(set(res.policy_variants.values())) > 1:
            res.notes.append("일수를 세는 방식에 따라 금액이 달라집니다. 계약서에서 일수 계산 기준을 확인해 주세요. 어느 방식이 맞는지는 정하지 않았습니다.")
    res.date_basis = calc.date_basis
    if calc.period_type is PeriodType.TERM and calc.reason_date_alternatives:
        for label, d in calc.reason_date_alternatives.items():  # 같은 일수 정책으로 날짜 기준만 바꿔 계산
            try:
                alt = calculate_annex3_2(_annex_inputs(calc.model_copy(update={"reason_date": d}), clause, policy), **kw)
                res.date_basis_variants[label] = alt.amount_exact
            except ValueError:
                pass
        if len(set(res.date_basis_variants.values())) > 1:
            res.notes.append("반환사유 발생일을 해지 요청일로 보느냐 도달일로 보느냐에 따라 금액이 달라집니다"
                             ". 계약서와 증빙에서 날짜 기준을 확인해 주세요. 어느 날짜가 맞는지는 정하지 않았습니다.")
    if calc.period_type is PeriodType.TERM and calc.total_days_alternatives:
        # 총 이용일수만 바꾸고 일수 정책·날짜 기준은 현재 값 그대로 둔다(변형끼리 조합하지 않는다).
        for label, total in calc.total_days_alternatives.items():
            try:
                alt = calculate_annex3_2(_annex_inputs(calc.model_copy(update={"total_days": total}), clause, policy), **kw)
                res.promotion_variants[label] = alt.amount_exact
            except ValueError as e:
                # 조용히 건너뛰지 않는다. 대표 원인은 경과일수가 총일수를 넘는 경우(예: 서비스 기간 안에서 해지)이고,
                # 다른 이유의 입력 불일치도 원문 메시지와 함께 알린다.
                res.notes.append(f"프로모션 변형 '{label}'(총 {total}일)은 입력이 일관되지 않아 계산하지 않았습니다"
                                 f"(경과일수가 총 이용일수를 넘어서는 경우 등). {_inconsistent_input_message(e)}")
    same_day = (calc.usage_start_date if calc.period_type is PeriodType.TERM else calc.first_use_date)
    if calc.reason_date and calc.reason_date == same_day:
        res.notes.append("당일 해지: 개시 후 분기 적용(법령 용어 관행 기준, 확인 필요)")
    if src.effective_from is None:
        res.notes.append("법령의 시행일 정보가 아직 등록되지 않았습니다. 시행일을 따로 확인해 주세요.")
    res.notes.extend(n.message for n in app.notes)
    return app, res


ASSUMPTION_LABEL = "현재 가정으로 계산한 금액"


_INPUT_LABELS = {
    "paid_amount": "결제액", "contract_start": "이용 시작일", "contract_days": "총 이용일수",
    "contract_sessions": "총 이용횟수", "used_sessions": "이용한 횟수", "termination_requested_at": "해지 요청 일시",
    "termination_arrived_at": "해지 도달 일시", "promotions": "가입 혜택",
}


def mark_assumptions(res: RuleResult, assumed_inputs: list[str]) -> RuleResult:
    """증빙 없는 입력(사용자 진술)이 하나라도 쓰였으면 공식 값(official_applicable)으로 나갈 수 없다.
    금액이 있는 공식 결과는 assumption_based 로 바꾸고, 확정치와 구분되도록 라벨을 붙인다."""
    res.assumed_inputs = list(assumed_inputs)
    if assumed_inputs:
        names = ", ".join(_INPUT_LABELS.get(name, "입력값") for name in assumed_inputs)
        res.notes.append(f"증빙 없이 사용자가 입력한 값을 사용했습니다({names}). 결과는 '{ASSUMPTION_LABEL}'이며 확정치가 아닙니다.")
        if res.kind is ResultKind.OFFICIAL_APPLICABLE and res.amount_exact is not None:
            res.kind = ResultKind.ASSUMPTION_BASED
    return res
