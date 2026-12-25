from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal as D

import pytest
from hypothesis import given, strategies as st

from refundkeeper.rules.gym_annex3_2 import AnnexInputs, Clause, PeriodType, calculate_annex3_2
from refundkeeper.schemas import ResultKind


def calc(rounding=ROUND_HALF_UP, mode="ROUND_HALF_UP", **kw):
    return calculate_annex3_2(AnnexInputs(**kw), rounding=rounding, rounding_mode_name=mode,
                              rule_version="t", kind=ResultKind.OFFICIAL_APPLICABLE)


# --- 가목/나목 × 개시 전/후 × 기간제/횟수제 ---
def test_ga_before_start():
    assert calc(fee=D(300000), clause=Clause.GA, started=False).amount_exact == D(270000)


def test_na_before_start():
    assert calc(fee=D(300000), clause=Clause.NA, started=False).amount_exact == D(330000)


def test_ga_term_after_start():  # 300000 - 300000*30/90 - 30000 = 170000
    r = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.TERM,
             elapsed_days=30, total_days=90)
    assert r.amount_exact == D(170000)
    assert r.rule_id == "gym_annex3_2" and r.rule_version == "t"


def test_na_term_after_start():  # 200000 + 30000
    r = calc(fee=D(300000), clause=Clause.NA, started=True, period_type=PeriodType.TERM,
             elapsed_days=30, total_days=90)
    assert r.amount_exact == D(230000)


def test_ga_sessions_after_start():  # 300000 - 300000*5/20 - 30000 = 195000
    r = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.SESSIONS,
             used_sessions=5, total_sessions=20)
    assert r.amount_exact == D(195000)


def test_na_sessions_after_start():  # 225000 + 30000
    r = calc(fee=D(300000), clause=Clause.NA, started=True, period_type=PeriodType.SESSIONS,
             used_sessions=5, total_sessions=20)
    assert r.amount_exact == D(255000)


# --- 경계값 ---
def test_zero_elapsed_equals_before_start():
    a = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.TERM,
             elapsed_days=0, total_days=90)
    b = calc(fee=D(300000), clause=Clause.GA, started=False)
    assert a.amount_exact == b.amount_exact


def test_full_use_negative_is_kept_and_flagged():
    r = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.TERM,
             elapsed_days=90, total_days=90)
    assert r.amount_exact == D(-30000)  # 0원 처리는 법령 해석 확인 전까지 하지 않는다
    assert r.status == "NEEDS_CONFIRMATION" and r.missing_facts
    na = calc(fee=D(300000), clause=Clause.NA, started=True, period_type=PeriodType.TERM,
              elapsed_days=90, total_days=90)
    assert na.amount_exact == D(30000) and na.status == "OK"


def test_zero_sessions_and_all_used():
    z = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.SESSIONS,
             used_sessions=0, total_sessions=20)
    assert z.amount_exact == D(270000)
    full = calc(fee=D(300000), clause=Clause.GA, started=True, period_type=PeriodType.SESSIONS,
                used_sessions=20, total_sessions=20)
    assert full.amount_exact == D(-30000)


def test_invalid_inputs_rejected():
    with pytest.raises(ValueError):
        AnnexInputs(fee=D(1), clause=Clause.GA, started=True, period_type=PeriodType.TERM,
                    elapsed_days=91, total_days=90)
    with pytest.raises(ValueError):
        AnnexInputs(fee=D(1), clause=Clause.GA, started=True)


# --- 원 미만 처리: exact / rounded 모두 저장 ---
def test_rounding_stores_exact_and_rounded():
    kw = dict(fee=D(100000), clause=Clause.GA, started=True, period_type=PeriodType.TERM,
              elapsed_days=1, total_days=3)  # 100000 - 33333.33.. - 10000 = 56666.66..
    up = calc(**kw)
    assert up.amount_exact != up.amount_exact.to_integral_value()
    assert up.amount_rounded == D(56667)
    down = calc(rounding=ROUND_DOWN, mode="ROUND_DOWN", **kw)
    assert down.amount_exact == up.amount_exact and down.amount_rounded == D(56666)
    assert "원 미만 처리 기준 확인 필요" in down.rounding_note and "ROUND_DOWN" in down.rounding_note


# --- hypothesis 속성 ---
fees = st.integers(0, 10_000_000).map(D)


@st.composite
def term_case(draw):
    total = draw(st.integers(1, 1000))
    return draw(fees), draw(st.integers(0, total)), total


@given(term_case())
def test_prop_ga_le_fee_and_na_ge_ga(c):
    fee, e, t = c
    kw = dict(fee=fee, started=True, period_type=PeriodType.TERM, elapsed_days=e, total_days=t)
    ga = calc(clause=Clause.GA, **kw).amount_exact
    na = calc(clause=Clause.NA, **kw).amount_exact
    assert ga <= fee
    assert na >= ga
    assert na <= fee + fee * D("0.1")  # 환급액 ≤ 결제액 + 위약금


@given(fees, st.integers(1, 1000), st.data())
def test_prop_monotone_decreasing_in_elapsed(fee, t, data):
    e1 = data.draw(st.integers(0, t))
    e2 = data.draw(st.integers(e1, t))
    for clause in Clause:
        kw = dict(fee=fee, clause=clause, started=True, period_type=PeriodType.TERM, total_days=t)
        assert calc(elapsed_days=e1, **kw).amount_exact >= calc(elapsed_days=e2, **kw).amount_exact


@given(fees, st.integers(1, 200), st.data())
def test_prop_monotone_decreasing_in_sessions(fee, t, data):
    u1 = data.draw(st.integers(0, t))
    u2 = data.draw(st.integers(u1, t))
    kw = dict(fee=fee, clause=Clause.GA, started=True, period_type=PeriodType.SESSIONS, total_sessions=t)
    assert calc(used_sessions=u1, **kw).amount_exact >= calc(used_sessions=u2, **kw).amount_exact


@given(term_case())
def test_prop_rounded_within_half_won(c):
    fee, e, t = c
    r = calc(fee=fee, clause=Clause.GA, started=True, period_type=PeriodType.TERM,
             elapsed_days=e, total_days=t)
    assert abs(r.amount_rounded - r.amount_exact) <= D("0.5")
