"""서비스 기간(개월)을 일수로 바꾸는 순수 함수. LLM 금지, 금액은 다루지 않는다.

변환 규칙(문서에 적힌 개월 수를 그대로 쓰고, 아래 두 가지만 가정한다 — 변형의 note 에 그대로 밝힌다)
1. 개월은 달력 개월이다(월말은 dateutil.relativedelta 가 그 달의 말일로 보정한다). 30일 환산이 아니다.
2. 서비스 기간은 이용기간의 끝에 붙는다('12개월 + 서비스 3개월').

미정(법령 해석이 필요해 임의로 정하지 않음): 달력 개월과 30일 환산 중 어느 쪽이 맞는지, 서비스 기간이 어디에 붙는지는
확인되지 않았다. 이 모듈은 산술만 하고 어느 해석이 맞는지는 정하지 않는다.
"""
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

CONVENTION_NOTE = "개월은 달력 개월로 환산했고 서비스 기간은 이용기간 끝에 붙는 것으로 보았습니다(확인 필요)"


def paid_days_when_total_includes_service(start: date, total_days: int, service_months: int) -> int | None:
    """계약서 총 이용일수(total_days)가 서비스 기간을 포함할 때, 서비스를 뺀 유료 기간의 일수.
    계산할 수 없으면(서비스가 전체 기간 이상 등) None."""
    if total_days < 1 or service_months < 1:
        return None
    # 마지막 날이 아니라 '마지막 날의 다음날'을 기준으로 개월을 빼면 월말 보정(6/30 + 2개월 = 8/30)이 생기지 않는다.
    end_exclusive = start + timedelta(days=total_days)
    paid_end = end_exclusive - relativedelta(months=service_months)
    if paid_end + relativedelta(months=service_months) != end_exclusive:
        return None   # 월말 보정 때문에 거꾸로 더해도 원래 날짜로 돌아오지 않으면 유료 기간을 하나로 정할 수 없다
    paid = (paid_end - start).days
    return paid if paid >= 1 else None


def total_days_when_paid_excludes_service(start: date, paid_days: int, service_months: int) -> int | None:
    """계약서 총 이용일수(paid_days)가 서비스 기간을 포함하지 않을 때, 서비스를 더한 전체 일수."""
    if paid_days < 1 or service_months < 1:
        return None
    paid_end_exclusive = start + timedelta(days=paid_days)   # 유료 기간 마지막 날의 다음날
    return (paid_end_exclusive + relativedelta(months=service_months) - start).days
