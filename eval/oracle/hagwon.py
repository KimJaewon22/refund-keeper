"""학원법 시행령 [별표 4] 정답 계산. 규칙 코드(src/refundkeeper)를 import 하지 않고 정확한 유리수로 따로 계산한다.

표를 처음부터 다시 읽은 독립 구현이다: 구간 판단은 경과 교습시간과 총 교습시간의 비율을 Fraction 으로 비교한다.
반환값은 (금액, 확인 필요 여부)이다.
- 경과가 정확히 1/3 또는 1/2 이면 어느 구간인지 정해지지 않았으므로 (None, True)
- 결과가 음수이면 0원으로 볼지 정해지지 않았으므로 (음수 값, True)
- 그 밖에는 (금액, False)
"""
from fractions import Fraction

ONE_THIRD, ONE_HALF = Fraction(1, 3), Fraction(1, 2)


def _fraction(value) -> Fraction:
    return Fraction(str(value))


def _band(elapsed: Fraction, total: Fraction):
    """경과 교습시간 구간. 반환: ('ok', 비율) 또는 ('edge', None)."""
    share = elapsed / total
    if share in (ONE_THIRD, ONE_HALF):
        return "edge", None
    if share < ONE_THIRD:
        return "ok", Fraction(2, 3)
    if share < ONE_HALF:
        return "ok", Fraction(1, 2)
    return "ok", Fraction(0)


def expected_hagwon_amount(case: dict) -> tuple[Fraction | None, bool]:
    paid = _fraction(case["paid"])
    reason = case["reason"]                   # "A" 격리, "B" 학원 측 교습 불가, "C" 학습자 본인 의사
    remote = _fraction(case["remote_lesson_amount"]) if case.get("remote_lesson_amount") else Fraction(0)

    if reason in ("A", "B"):
        value = paid - paid / int(case["period_days"]) * int(case["elapsed_days"])
        return _finish(value, remote)

    if not case["started"]:
        return _finish(paid, remote)

    study_room = case["provider"] == "study_room"
    # 1개월 초과이면 사유가 발생한 달의 교습비등을 기준 금액으로 삼고 나머지 달의 교습비등을 더한다.
    over = case["over_one_month"]
    base = _fraction(case["reason_month_fee"]) if over else paid
    extra = _fraction(case["other_months_fee"]) if over else Fraction(0)

    if study_room:
        value = base - _fraction(case["daily_fee"]) * int(case["used_days"])
        return _finish(value + extra, remote)

    kind, share = _band(_fraction(case["elapsed_lesson_hours"]), _fraction(case["total_lesson_hours"]))
    if kind == "edge":
        return None, True
    return _finish(base * share + extra, remote)


def _finish(value: Fraction, remote: Fraction) -> tuple[Fraction, bool]:
    value -= remote
    return value, value < 0
