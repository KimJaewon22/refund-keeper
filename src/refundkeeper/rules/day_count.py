"""날짜 → 경과일수 변환. 설정 day_count_policy 로 분리한다.

어느 방식이 법적으로 맞는지는 정하지 않았다(TODO/질문). 기본값은 inclusive_end 이며 그 근거는 법령이 아니라
총 이용일수(양 끝 포함)와 경과일수 규약의 일관성이다. 다른 정책으로 셌을 때의 금액도 함께 계산해
결과에 "정책별 금액 차이"로 보여준다.

  exclusive_end: 이용개시일은 산입, 반환사유 발생일(해지일)은 불산입  → elapsed = (reason - start).days
  inclusive_end: 이용개시일과 반환사유 발생일 모두 산입              → elapsed = (reason - start).days + 1

TODO: 계약서가 일수 계산 방식을 명시하면 그것을 우선한다. 아래 resolve_policy 는 분기만 두었고,
      계약서에서 그 문구를 추출하는 부분은 M2 이후 구현(현재는 호출자가 contract_policy 를 넘겨야 함).
"""
from datetime import date
from enum import StrEnum


class DayCountPolicy(StrEnum):
    EXCLUSIVE_END = "exclusive_end"
    INCLUSIVE_END = "inclusive_end"


def resolve_policy(setting: DayCountPolicy, contract_policy: DayCountPolicy | None) -> tuple[DayCountPolicy, str]:
    """(적용 정책, 출처). 계약서 명시가 있으면 우선."""
    if contract_policy is not None:
        return contract_policy, "contract"
    return setting, "setting"


def elapsed_days(start: date, reason_date: date, policy: DayCountPolicy) -> int:
    if reason_date < start:
        raise ValueError("반환사유 발생일이 이용개시일보다 앞서면 경과일수를 세지 않는다(개시 전)")
    d = (reason_date - start).days
    return d + 1 if policy is DayCountPolicy.INCLUSIVE_END else d
