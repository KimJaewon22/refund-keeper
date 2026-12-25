"""학원·교습소(학원법 시행령 별표 4) 제한 범위 입력·결과 모델. 헬스장 Case 와 분리해 기존 직렬화·지문을 바꾸지 않는다."""
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field

from refundkeeper.schemas.result import RuleResult


class HagwonProvider(StrEnum):
    ACADEMY = "academy"              # 학원
    GYOSUPSO = "gyosupso"            # 교습소
    STUDY_ROOM = "study_room"        # 독서실(이번 범위 밖)
    PRIVATE_TUTOR = "private_tutor"  # 개인과외교습자(이번 범위 밖)
    OTHER = "other"                  # 학원·교습소 등록 근거가 없는 강좌 등(적용 여부 불확실)


class HagwonReason(StrEnum):
    LEARNER_WITHDRAWAL = "learner_withdrawal"  # 제18조제2항제3호 학습자 본인 포기
    PROVIDER_UNABLE = "provider_unable"        # 제1호의2·제2호 교습 제공 불가
    ISOLATION = "isolation"                    # 제1호 학습자 격리(이번 범위 밖)


class LessonMode(StrEnum):
    OFFLINE = "offline"
    REMOTE = "remote"


class HagwonFacts(BaseModel):
    """사용자 진술(user_*)과 증빙에서 읽은 값(doc_*·날짜·금액)을 구분해 담는다. 계산 입력은 코드만 읽는다."""
    # 사용자 진술
    provider_type: HagwonProvider | None = None
    lesson_mode: LessonMode | None = None
    return_reason: HagwonReason | None = None
    period_within_one_month: bool | None = None
    # 증빙에서 읽은 값
    doc_provider_type: HagwonProvider | None = None
    doc_lesson_mode: LessonMode | None = None
    gym_signal: bool = False                 # 헬스장 계약 필드(계약 일수·횟수 등)가 읽혔는가
    paid_amount: Decimal | None = Field(default=None, ge=0)
    course_start: date | None = None
    course_end: date | None = None
    total_lesson_hours: Decimal | None = Field(default=None, gt=0)
    elapsed_hours_attendance: Decimal | None = Field(default=None, ge=0)   # 출석부 기준
    elapsed_hours_timetable: Decimal | None = Field(default=None, ge=0)    # 시간표 경과 기준
    termination_requested_at: datetime | None = None
    unable_from: date | None = None          # 사업자가 교습을 제공할 수 없게 된 날


class HagwonOutcome(BaseModel):
    decision: str                                        # COMPLETE | HOLD | GUIDANCE
    hold_reasons: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)     # 증빙·진술에서 더 필요한 필드 이름
    messages: list[str] = Field(default_factory=list)    # 사용자에게 보여 줄 한국어 설명(법적 결론 아님)
    result: RuleResult | None = None
    reference_amounts: dict[str, Decimal] = Field(default_factory=dict)  # 가정별 참고 금액(공식 금액 아님)
