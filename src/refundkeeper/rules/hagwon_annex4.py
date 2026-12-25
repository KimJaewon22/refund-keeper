"""학원법 시행령 [별표 4] 교습비등 반환기준(제18조제3항 관련) 계산 (순수 함수, LLM 금지).

원문: rules/sources/hagwon_decree_annex4.yaml (법제처 별표 화면, 표 구조를 이미지와 눈 대조함).
아직 엔진·그래프·화면에는 연결하지 않았다. 입력은 호출자가 증빙이나 사용자 진술에서 정리해 넘긴다.

반환금액(납부액 = 이미 납부한 교습비등)
- 학습자 격리(A: 제18조제2항제1호) 또는 교습·학습장소 제공 불가 등(B: 제1호의2 등록 말소·교습소 폐지·정지명령, 제2호 교습 불가):
    납부액 − (납부액 ÷ 교습기간 일수 × 교습 시작일부터 사유 발생일 전날까지 일수)
- 학습자 본인 의사(C), 교습기간 1개월 이내, 독서실 제외:
    시작 전 전액 / 시작 후 총 교습시간의 1/3 경과 전 납부액의 2/3 / 1/3~1/2 경과 전 1/2 / 1/2 경과 후 없음
- C, 1개월 이내, 독서실: 사용 전 전액 / 사용 후 납부액 − (게시된 1일 교습비등 × 사용 시작일부터 포기일 전날까지 일수)
- C, 1개월 초과: 시작 전 전액 / 시작 후 [사유가 발생한 해당 월을 위 1개월 이내 기준으로 산출한 금액] + 나머지 월의 교습비등 전액
- 비고 2: 원격교습은 실제 수강한 부분에 해당하는 금액을 뺀다.

TODO(법령 해석 필요, 임의 결정 금지 — docs/hagwon-design.md 5절):
  1. 일할계산을 납부액÷교습기간 일수로 보는 것은 가장 단순한 읽기이며 확인이 필요하다. 일수는 호출자가 센다.
  2. 구간 경계(경과가 정확히 1/3 또는 1/2)는 어느 구간인지 정하지 않는다: 금액을 내지 않고 두 후보를 policy_variants 로 함께 보여준다.
  3. "나머지 월"이 어느 달들인지는 정하지 않는다: 호출자가 other_months_fee 로 합계를 넘긴다.
  4. 결과가 음수이면 0원으로 볼지 확인이 필요해 음수 그대로 두고 NEEDS_CONFIRMATION 으로 표시한다.
  5. 원 미만 처리는 설정값을 따른다. 경과시간 산정(출석 기준인지 시간표 기준인지)은 호출자 책임이다.
"""
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, model_validator

from refundkeeper.money import won
from refundkeeper.schemas.result import ResultKind, RuleResult

RULE_ID = "hagwon_decree_annex4"


class Reason(StrEnum):
    ISOLATION = "제18조제2항제1호(학습자 격리)"                  # A
    PROVIDER_UNABLE = "제18조제2항제1호의2·제2호(등록 말소·교습소 폐지·교습정지명령, 또는 교습·학습장소 제공 불가)"  # B
    LEARNER_WITHDRAWAL = "제18조제2항제3호(학습자 본인 의사)"      # C


class Provider(StrEnum):
    ACADEMY = "학원·교습소·개인과외교습자"
    STUDY_ROOM = "독서실"


class HagwonInputs(BaseModel):
    paid: Decimal = Field(ge=0)                       # 이미 납부한 교습비등
    reason: Reason
    provider: Provider = Provider.ACADEMY
    started: bool = True                              # 교습(학습장소 사용) 시작 후인가
    over_one_month: bool = False                      # 교습기간(사용기간)이 1개월을 초과하는가
    # A·B
    period_days: int | None = Field(default=None, gt=0)    # 교습기간 일수
    elapsed_days: int | None = Field(default=None, ge=0)   # 교습 시작일부터 사유 발생일 전날까지 일수
    # C 학원·교습소·개인과외: 구간 판단(1개월 초과이면 사유가 발생한 해당 월 기준)
    total_lesson_hours: Decimal | None = Field(default=None, gt=0)
    elapsed_lesson_hours: Decimal | None = Field(default=None, ge=0)
    # C 독서실
    daily_fee: Decimal | None = Field(default=None, ge=0)  # 법 제15조제3항 전단에 따라 게시된 1일 교습비등
    used_days: int | None = Field(default=None, ge=0)      # 사용 시작일부터 포기한 날 전날까지 일수(1개월 초과이면 해당 월 기준)
    # C 1개월 초과
    reason_month_fee: Decimal | None = Field(default=None, ge=0)   # 사유가 발생한 해당 월의 교습비등
    other_months_fee: Decimal | None = Field(default=None, ge=0)   # 나머지 월의 교습비등 합계(어느 달인지는 호출자가 정한다)
    # 비고 2
    remote_lesson_amount: Decimal | None = Field(default=None, ge=0)  # 원격교습 실제 수강 부분에 해당하는 금액

    @model_validator(mode="after")
    def _check(self):
        if self.reason is not Reason.LEARNER_WITHDRAWAL:
            if self.period_days is None or self.elapsed_days is None:
                raise ValueError("제1호·제1호의2·제2호 반환사유는 period_days, elapsed_days 가 필요합니다")
            if self.elapsed_days > self.period_days:
                raise ValueError("elapsed_days 가 period_days 를 초과")
            return self
        if not self.started:
            return self
        if self.over_one_month and (self.reason_month_fee is None or self.other_months_fee is None):
            raise ValueError("1개월 초과는 reason_month_fee, other_months_fee 가 필요합니다")
        if self.provider is Provider.STUDY_ROOM:
            if self.daily_fee is None or self.used_days is None:
                raise ValueError("독서실은 daily_fee, used_days 가 필요합니다")
        else:
            if self.total_lesson_hours is None or self.elapsed_lesson_hours is None:
                raise ValueError("학원·교습소·개인과외는 total_lesson_hours, elapsed_lesson_hours 가 필요합니다")
            if self.elapsed_lesson_hours > self.total_lesson_hours:
                raise ValueError("elapsed_lesson_hours 가 total_lesson_hours 를 초과")
        return self


def _month_basis(inp: HagwonInputs, fee: Decimal) -> tuple[list[tuple[str, Decimal]], str]:
    """1개월 이내 기준으로 fee 에 대한 반환금액 후보를 돌려준다. 경계에서는 후보가 둘이다."""
    if inp.provider is Provider.STUDY_ROOM:
        amount = fee - inp.daily_fee * inp.used_days
        return [("", amount)], f"{won(fee)} − {won(inp.daily_fee)}×{inp.used_days}일"
    elapsed, total = inp.elapsed_lesson_hours, inp.total_lesson_hours
    frac = f"{elapsed}/{total}"
    # 비율을 나눗셈으로 비교하면 1/3 같은 경계가 정밀도에 좌우되므로 곱셈으로 정확히 비교한다.
    if elapsed * 3 < total:
        return [("", fee * 2 / 3)], f"{won(fee)}×2/3 (경과 {frac} < 1/3)"
    if elapsed * 3 == total:
        return [("1/3 경과 전 구간", fee * 2 / 3), ("1/3 경과 후 구간", fee / 2)], f"경과 {frac} = 정확히 1/3"
    if elapsed * 2 < total:
        return [("", fee / 2)], f"{won(fee)}×1/2 (경과 {frac}, 1/3 초과 1/2 미만)"
    if elapsed * 2 == total:
        return [("1/2 경과 전 구간", fee / 2), ("1/2 경과 후 구간", Decimal(0))], f"경과 {frac} = 정확히 1/2"
    return [("", Decimal(0))], f"없음 (경과 {frac} > 1/2)"


def calculate_annex4(inp: HagwonInputs, *, rounding: str, rounding_mode_name: str, rule_version: str,
                     kind: ResultKind) -> RuleResult:
    """kind 는 호출자(엔진)가 적용 요건 판정 결과에 따라 지정한다."""
    paid = inp.paid
    inputs = {"납부액(이미 납부한 교습비등)": won(paid), "반환사유": inp.reason.value, "사업자 유형": inp.provider.value,
              "교습 시작": "후" if inp.started else "전"}
    notes: list[str] = []
    candidates: list[tuple[str, Decimal]]

    if inp.reason is not Reason.LEARNER_WITHDRAWAL:
        inputs.update({"교습기간 일수": str(inp.period_days), "경과 일수": str(inp.elapsed_days)})
        candidates = [("", paid - paid / inp.period_days * inp.elapsed_days)]
        formula = (f"납부액 − (납부액 ÷ 교습기간 일수 × 경과 일수) = {won(paid)} − ({won(paid)} ÷ {inp.period_days} × {inp.elapsed_days})")
        notes.append("일할계산을 납부액÷교습기간 일수로 보았습니다. 이 해석과 일수를 세는 방식은 확인이 필요합니다.")
    elif not inp.started:
        candidates, formula = [("", paid)], "시작 전 납부액 전액"
    elif not inp.over_one_month:
        candidates, detail = _month_basis(inp, paid)
        formula = f"교습기간 1개월 이내: {detail}"
        inputs["교습기간"] = "1개월 이내"
    else:
        month, detail = _month_basis(inp, inp.reason_month_fee)
        other = inp.other_months_fee
        candidates = [(label, amount + other) for label, amount in month]
        formula = f"교습기간 1개월 초과: [사유 발생 월 {detail}] + 나머지 월 {won(other)}"
        inputs.update({"교습기간": "1개월 초과", "사유 발생 월 교습비등": won(inp.reason_month_fee),
                       "나머지 월 교습비등 합계": won(other)})
        notes.append("'나머지 월'이 어느 달인지는 호출자가 정해 넘긴 합계를 그대로 썼습니다. 확인이 필요합니다.")

    if inp.remote_lesson_amount:
        candidates = [(label, amount - inp.remote_lesson_amount) for label, amount in candidates]
        formula += f" − 원격교습 실제 수강 금액 {won(inp.remote_lesson_amount)}"
        inputs["원격교습 실제 수강 금액"] = won(inp.remote_lesson_amount)

    res = RuleResult(rule_id=RULE_ID, rule_version=rule_version, kind=kind, clause=inp.reason.value,
                     rounding_note=f"원 미만 처리 기준 확인 필요. 화면 표시에는 {rounding_mode_name} 설정 적용.",
                     formula=formula, inputs=inputs, notes=notes)
    if len(candidates) > 1:
        # 경과가 정확히 구간 경계에 있으면 어느 구간인지 정하지 않는다: 금액을 내지 않고 두 후보를 함께 보여준다.
        res.status = "NEEDS_CONFIRMATION"
        res.missing_facts.append("경과 교습시간이 정확히 구간 경계(1/3 또는 1/2)에 있어 어느 구간인지 확인이 필요합니다.")
        for label, amount in candidates:
            res.policy_variants[label] = amount
        return res
    exact = candidates[0][1]
    res.amount_exact = exact
    res.amount_rounded = exact.quantize(Decimal("1"), rounding=rounding)
    if exact < 0:
        res.status = "NEEDS_CONFIRMATION"
        res.missing_facts.append("계산값이 음수입니다. 0원으로 볼지는 법령 해석 확인이 필요합니다.")
    return res
