"""프로모션(가입 혜택) 스키마. 금액은 Decimal, 확정은 증빙 인용구가 있을 때만.

이 모듈은 사실의 기록만 한다. 서비스 기간을 분모에 넣을지, 사은품을 공제할 수 있는지 같은 해석은
여기서 정하지 않는다(TODO: 법령 해석 필요, 임의 결정 금지 — config.py 의 설정값과 rules 엔진의 변형 병기 참고).
"""
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field as PField, model_validator

from .field import Evidence, FieldStatus


class PromotionType(StrEnum):
    SERVICE_PERIOD = "service_period"          # 서비스 기간 추가(예: 12개월 + 3개월)
    LIST_PRICE_DISCOUNT = "list_price_discount"  # 정상가 대비 할인
    FREE_SERVICE = "free_service"              # 무료 PT·부가서비스(횟수 또는 가치)
    GIFT = "gift"                              # 사은품
    PAYBACK = "payback"                        # 페이백·캐시백
    NONREFUNDABLE_CLAUSE = "nonrefundable_clause"  # '환불불가 특가' 등 문구(계산에 쓰지 않고 경고만)


class Promotion(BaseModel):
    type: PromotionType
    label: str = ""                            # 계약서·영수증에 적힌 문구(요약)
    amount: Decimal | None = PField(default=None, ge=0)   # 금액성 항목(할인액, 사은품·페이백 가치 등)
    days: int | None = PField(default=None, ge=1)         # 서비스 기간(문서에 일수로 적힌 경우만)
    # 개월을 일수로 바꾸는 방법(달력 개월 vs 30일)은 정하지 않았다(TODO). 문서에 적힌 개월 수를 그대로 둔다.
    months: int | None = PField(default=None, ge=1)
    percent: Decimal | None = PField(default=None, ge=0, le=100)   # 문서에 적힌 할인율(%)
    sessions: int | None = PField(default=None, ge=1)     # 무료 PT 등 횟수
    status: FieldStatus = FieldStatus.MISSING  # confirmed 는 증빙 인용구가 있을 때만
    evidence: list[Evidence] = PField(default_factory=list)
    updated_by: str = "system"                 # system | user | vlm

    @model_validator(mode="after")
    def _confirmed_needs_evidence(self):
        # 증빙 없는 사용자 진술은 USER_STATED 로만 표시한다(확정치와 구분).
        if self.status is FieldStatus.CONFIRMED and not self.evidence:
            raise ValueError("confirmed 프로모션에는 증빙(인용구)이 필요합니다")
        return self
