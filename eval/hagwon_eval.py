"""학원법 시행령 별표 4 계산 평가. 실행: uv run --no-sync python -X utf8 -m eval.hagwon_eval

정답은 eval/oracle/hagwon.py 가 규칙 코드를 import 하지 않고 유리수로 독립 계산한다. 사건은 모두 가상이다.
이 평가는 코드가 표를 정확히 구현했는지 확인한다. 표를 어떻게 읽었는지(해석)는 오라클도 같은 읽기를 쓰므로 독립 검증이 아니다.
"""
import json
import sys
from fractions import Fraction
from pathlib import Path

from eval.oracle.hagwon import expected_hagwon_amount
from refundkeeper.config import Settings
from refundkeeper.rules.hagwon_annex4 import HagwonInputs, Provider, Reason, calculate_annex4
from refundkeeper.schemas.result import ResultKind
from refundkeeper.stats import format_rate

CASES = Path(__file__).parent / "cases" / "synthetic" / "hagwon_annex4_v1.json"
TOLERANCE = Fraction(1, 10**12)
REASONS = {"A": Reason.ISOLATION, "B": Reason.PROVIDER_UNABLE, "C": Reason.LEARNER_WITHDRAWAL}
PROVIDERS = {"academy": Provider.ACADEMY, "study_room": Provider.STUDY_ROOM}


def load_cases() -> list[dict]:
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    if len({case["case_id"] for case in cases}) != len(cases):
        raise ValueError("평가 사건 식별자가 중복되었습니다.")
    return cases


def to_inputs(raw: dict) -> HagwonInputs:
    values = {k: v for k, v in raw.items() if k not in ("reason", "provider")}
    values["reason"] = REASONS[raw["reason"]]
    values["provider"] = PROVIDERS[raw.get("provider", "academy")]
    return HagwonInputs.model_validate(values)


def run_case(case: dict, settings: Settings | None = None):
    settings = settings or Settings()
    return calculate_annex4(to_inputs(case["inputs"]), rounding=settings.rounding(),
                            rounding_mode_name=settings.rounding_mode, rule_version="2026-10-01",
                            kind=ResultKind.OFFICIAL_APPLICABLE)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    cases = load_cases()
    amount_ok = withheld_ok = flag_ok = 0
    shown = withheld = 0
    for case in cases:
        expected, needs = expected_hagwon_amount(case["inputs"])
        result = run_case(case)
        flag_ok += (result.status == "NEEDS_CONFIRMATION") == needs
        if expected is None:
            withheld += 1
            withheld_ok += result.amount_exact is None
        else:
            shown += 1
            amount_ok += result.amount_exact is not None and abs(Fraction(result.amount_exact) - expected) <= TOLERANCE
    print(f"학원법 시행령 별표 4 · 가상 사건 {len(cases)}건")
    print(f"  금액 일치율            {format_rate(amount_ok, shown)}")
    print(f"  금액 보류 정확도       {format_rate(withheld_ok, withheld)}   (경계처럼 구간이 정해지지 않으면 금액을 내지 않는다)")
    print(f"  확인 필요 표시 일치율  {format_rate(flag_ok, len(cases))}")
    print("  한계: 코드 구현의 독립 검증이며 표 해석의 독립 검증이 아니다. 일할계산, 구간 경계, 나머지 월의 해석은 확인이 필요하다.")


if __name__ == "__main__":
    main()
