"""채팅 후보 스키마. 금액·법적 결론 필드는 두지 않는다(모델이 만들 수 없게 스키마에서 막는다).

- 모든 후보는 원문 인용(quote)을 가져야 하고, 인용이 원문에 없으면 verify 단계에서 폐기된다.
- 애매한 해지 의사, 해지 도달일 후보, 시각을 못 읽은 후보는 항상 사용자 확인이 필요하다.
TODO(질문): 해지 도달일 확정 방식은 legal-open-items.md 5항 미결이다. 지금은 후보 제시까지만 한다.
"""
from datetime import datetime
from enum import Enum

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

# TODO(질문): 해지 도달일을 채팅에서 확정할지(요청 시각 vs 사업자 확인 시각)는 미결(legal-open-items.md 5항).
# 지금은 후보 제시까지만 한다.
ARRIVAL_DATE_POLICY: Literal["candidate_only"] = "candidate_only"


class CandidateKind(str, Enum):
    CANCEL_INTENT = "cancel_intent"        # 해지 의사 표시
    CANCEL_REQUEST_TIME = "cancel_request_time"  # 해지 요청 시각(후보)
    SELLER_OFFER = "seller_offer"          # 사업자의 환불 제안
    SELLER_REFUSAL = "seller_refusal"      # 사업자의 환불 거절
    DEDUCTION_MENTION = "deduction_mention"  # 공제 언급


class Strength(str, Enum):
    CLEAR = "clear"
    AMBIGUOUS = "ambiguous"


class DeductionType(str, Enum):
    PENALTY = "penalty"        # 위약금
    CARD_FEE = "card_fee"      # 카드수수료
    GIFT = "gift"              # 사은품


class ChatCandidate(BaseModel):
    """모델·규칙이 낸 후보. 금액 필드가 없다. extra 는 거부해 금액·결론 필드가 끼어들지 못하게 한다."""
    model_config = ConfigDict(extra="forbid")

    kind: CandidateKind
    quote: str = Field(min_length=1, max_length=300)
    strength: Strength | None = None             # cancel_intent 만 사용
    deduction: DeductionType | None = None       # deduction_mention 만 사용


class VerifiedCandidate(BaseModel):
    kind: CandidateKind
    quote: str
    start: int                                   # 마스킹된 원문에서의 위치(코드가 계산, 모델 값 아님)
    end: int
    strength: Strength | None = None
    deduction: DeductionType | None = None
    requested_at: datetime | None = None         # cancel_request_time: 코드 파서가 인용에서 읽은 값만. 못 읽으면 None
    source: str = "rules"                        # rules | model

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_user_confirmation(self) -> bool:
        if self.kind is CandidateKind.CANCEL_INTENT:
            return self.strength is not Strength.CLEAR     # 애매하거나 강도 불명이면 확정하지 않는다
        if self.kind is CandidateKind.CANCEL_REQUEST_TIME:
            return True                                    # 도달일·요청 시각은 후보 제시까지만(미결 5항)
        return True                                        # 사업자 제안·거절·공제 언급도 사용자 확인 뒤 사건에 반영한다


class ChatExtraction(BaseModel):
    engine: str                                  # rules | model | rules_fallback
    masked_text: str                             # 외부로 나간(나갈) 텍스트. 후보 위치는 이 텍스트 기준
    masking_summary: dict[str, int] = Field(default_factory=dict)
    candidates: list[VerifiedCandidate] = Field(default_factory=list)
    discarded: int = 0                           # 인용 검증에 실패해 버린 후보 수
    notes: list[str] = Field(default_factory=list)
