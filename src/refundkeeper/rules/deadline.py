"""시행령 제21조의3: 반환사유 발생일부터 3영업일 내 반환, 지연 시 연 15% 지연이자.

- 환급액 계산(gym_annex3_2)과 분리된 별도 항목이다. 적용 요건이 APPLICABLE 로 확인된 사건에만 표시한다.
- 사용자가 정하는 회신 요청일(user_requested_reply_date)은 법정 기한과 별도 필드다.

미정(법령 해석이 필요해 임의로 정하지 않음) — 아래 가정은 임시이며 결과의 assumptions 에 항상 노출한다.
  1. 영업일 정의: 토·일과 `holidays` 라이브러리(KR)의 공휴일을 제외. 달력을 직접 만들지 않는다.
     라이브러리에 없는 임시공휴일 등은 extra_holidays 로 받는다.
  2. 3영업일 기산: 반환사유 발생일 당일은 산입하지 않음(다음 영업일부터 1일).
  3. 지연이자 기산: 법정 기한 다음 날부터 실제 반환일까지, 단리, 연 365일 기준.
"""
from datetime import date, timedelta
from decimal import Decimal

import holidays as holidays_lib

from pydantic import BaseModel, Field

from refundkeeper.schemas.result import Applicability, ApplicabilityResult

BUSINESS_DAYS = 3
ANNUAL_DELAY_RATE = Decimal("0.15")
DAYS_IN_YEAR = 365

ASSUMPTIONS = [
    "영업일은 토·일과 공휴일(holidays 라이브러리 KR 기준)을 제외했습니다. 임시공휴일 등은 누락될 수 있습니다.",
    "반환사유 발생일 당일은 3영업일에 산입하지 않았습니다(해석 확인 필요).",
    "지연이자는 기한 다음 날부터 단리, 연 365일 기준으로 계산했습니다(해석 확인 필요).",
]


class DeadlineInfo(BaseModel):
    status: str                                   # OK | NOT_SHOWN
    reason_date: date | None = None               # 기한 계산에 쓴 반환사유 발생일(기준별)
    legal_due_date: date | None = None            # 법정 기한(가정 포함)
    user_requested_reply_date: date | None = None  # 사용자 지정 회신 요청일 (법정 기한과 별개)
    delay_days: int | None = None
    delay_interest_exact: Decimal | None = None
    assumptions: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


def add_business_days(start: date, n: int, extra_holidays: frozenset[date] = frozenset()) -> date:
    kr = holidays_lib.country_holidays("KR", years=range(start.year, start.year + 2))
    d, left = start, n
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in kr and d not in extra_holidays:
            left -= 1
    return d


def delay_interest(refund_amount: Decimal, delay_days: int) -> Decimal:
    if delay_days <= 0:
        return Decimal(0)
    return refund_amount * ANNUAL_DELAY_RATE * delay_days / DAYS_IN_YEAR


def build_deadline_info(applicability: ApplicabilityResult, reason_date: date | None,
                        refund_amount: Decimal | None = None, actual_refund_date: date | None = None,
                        user_requested_reply_date: date | None = None,
                        extra_holidays: frozenset[date] = frozenset()) -> DeadlineInfo:
    if applicability.status is not Applicability.APPLICABLE:
        return DeadlineInfo(status="NOT_SHOWN", user_requested_reply_date=user_requested_reply_date,
                            reasons=["적용 요건이 확인되지 않아 법정 기한·지연이자를 표시하지 않습니다."])
    if reason_date is None:
        return DeadlineInfo(status="NOT_SHOWN", user_requested_reply_date=user_requested_reply_date,
                            reasons=["반환사유 발생일이 확인되지 않았습니다."])
    due = add_business_days(reason_date, BUSINESS_DAYS, extra_holidays)
    info = DeadlineInfo(status="OK", reason_date=reason_date, legal_due_date=due, assumptions=list(ASSUMPTIONS),
                        user_requested_reply_date=user_requested_reply_date)
    if actual_refund_date is not None and refund_amount is not None:
        info.delay_days = max((actual_refund_date - due).days, 0)
        info.delay_interest_exact = delay_interest(refund_amount, info.delay_days)
    return info
