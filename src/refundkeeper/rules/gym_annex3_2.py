"""시행령 별표 3의2 이용료 반환 계산 (순수 함수, LLM 금지).

- 위약금 = 이용료의 10%. 이용료 = 이용자가 낸 총액(계약금·입회금·가입비·부대시설 이용료 포함, 보증금 제외).
  → 이 함수는 이미 합산된 이용료(fee)를 입력으로 받는다. 합산·보증금 제외는 호출 전 단계 책임.
- 가목(일반이용자 본인 사정): 개시 전 이용료 − 위약금 / 개시 후 [이용료 − 이용료×경과/총] − 위약금
- 나목(영업 계속 불가): 개시 전 이용료 + 위약금 / 개시 후 같은 잔여분 + 위약금
- 중간값은 Decimal 전체 정밀도 유지. 원 미만 처리는 법령 규정이 없어 설정값(rounding)을 적용한다.

미정(법령 해석이 필요해 임의로 정하지 않음):
  1. 경과일수를 날짜에서 세는 방법(이용개시일·해지일 포함 여부) → 이 함수는 elapsed_days 정수를 입력으로 받음.
  2. 개시 후 가목 결과가 음수일 때 0원으로 볼지 → 음수 그대로 저장하고 NEEDS_CONFIRMATION 표시.
"""
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, model_validator

from refundkeeper.money import won
from refundkeeper.schemas.result import ResultKind, RuleResult

RULE_ID = "gym_annex3_2"
PENALTY_RATE = Decimal("0.1")  # 별표 3의2: 이용료의 10%


class Clause(StrEnum):
    GA = "가목"  # 일반이용자 본인 사정
    NA = "나목"  # 폐업·휴업 등 영업 계속 불가 (확인된 경우에만)


class PeriodType(StrEnum):
    TERM = "기간제"
    SESSIONS = "횟수제"


class AnnexInputs(BaseModel):
    fee: Decimal = Field(ge=0)
    clause: Clause
    started: bool  # 이용개시일 도래 여부
    period_type: PeriodType | None = None
    elapsed_days: int | None = Field(default=None, ge=0)
    total_days: int | None = Field(default=None, gt=0)
    used_sessions: int | None = Field(default=None, ge=0)
    total_sessions: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check_started_fields(self):
        if not self.started:
            return self
        if self.period_type is PeriodType.TERM:
            if self.elapsed_days is None or self.total_days is None:
                raise ValueError("개시 후 기간제는 elapsed_days, total_days 필요")
            if self.elapsed_days > self.total_days:
                raise ValueError("elapsed_days 가 total_days 를 초과")
        elif self.period_type is PeriodType.SESSIONS:
            if self.used_sessions is None or self.total_sessions is None:
                raise ValueError("개시 후 횟수제는 used_sessions, total_sessions 필요")
            if self.used_sessions > self.total_sessions:
                raise ValueError("used_sessions 가 total_sessions 를 초과")
        else:
            raise ValueError("개시 후에는 period_type 필요")
        return self


def calculate_annex3_2(inp: AnnexInputs, *, rounding: str, rounding_mode_name: str,
                       rule_version: str, kind: ResultKind) -> RuleResult:
    """kind 는 호출자(엔진)가 적용 요건 판정 결과에 따라 지정한다."""
    fee = inp.fee
    penalty = fee * PENALTY_RATE
    paid, fine = won(fee, rounding), won(penalty, rounding)
    inputs = {"이용료": paid, "위약금(10%)": fine, "조항": inp.clause.value,
              "이용개시": "이후" if inp.started else "전"}
    sign = "−" if inp.clause is Clause.GA else "+"

    if not inp.started:
        base = fee
        formula = f"이용료 {sign} 위약금 = {paid} {sign} {fine}"
    else:
        if inp.period_type is PeriodType.TERM:
            used_part = fee * inp.elapsed_days / inp.total_days
            inputs.update({"경과일수": str(inp.elapsed_days), "총 이용일수": str(inp.total_days)})
            frac = f"{inp.elapsed_days}/{inp.total_days}"
        else:
            used_part = fee * inp.used_sessions / inp.total_sessions
            inputs.update({"이용횟수": str(inp.used_sessions), "총 횟수": str(inp.total_sessions)})
            frac = f"{inp.used_sessions}/{inp.total_sessions}"
        base = fee - used_part
        formula = f"[이용료 − 이용료×{frac}] {sign} 위약금 = [{paid} − {paid}×{frac}] {sign} {fine}"

    exact = base - penalty if inp.clause is Clause.GA else base + penalty
    rounded = exact.quantize(Decimal("1"), rounding=rounding)

    res = RuleResult(
        rule_id=RULE_ID, rule_version=rule_version, kind=kind, clause=inp.clause.value,
        amount_exact=exact, amount_rounded=rounded,
        rounding_note=f"원 미만 처리 기준 확인 필요. 화면 표시에는 {rounding_mode_name} 설정 적용.",
        formula=formula, inputs=inputs,
    )
    if exact < 0:
        res.status = "NEEDS_CONFIRMATION"
        res.missing_facts.append("계산값이 음수입니다. 0원으로 볼지는 법령 해석 확인이 필요합니다.")
    return res
