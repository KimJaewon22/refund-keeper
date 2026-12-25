"""증빙에서 읽은 문자열 값과 사용자 진술을 HagwonFacts 로 옮긴다(학원 전용, 헬스장 추출 경로와 분리).

문자열 → 숫자·날짜 변환은 기존 extract.pipeline 의 파서를 그대로 쓴다. 이 모듈은 계산하지 않는다.
"""
import re
from decimal import Decimal

from refundkeeper.extract.pipeline import parse_amount, parse_date, parse_datetime
from refundkeeper.schemas.hagwon import HagwonFacts, HagwonProvider, HagwonReason, LessonMode

GYM_ONLY_FIELDS = ("contract_days", "contract_sessions", "used_sessions")


def parse_hours(text: str | None) -> Decimal | None:
    m = re.search(r"\d+(?:\.\d+)?", (text or "").replace(",", ""))
    return Decimal(m.group()) if m else None


def provider_from_text(text: str | None) -> HagwonProvider | None:
    if not text or not text.strip():
        return None
    if "독서실" in text:
        return HagwonProvider.STUDY_ROOM
    if "개인과외" in text:
        return HagwonProvider.PRIVATE_TUTOR
    if "교습소" in text:
        return HagwonProvider.GYOSUPSO
    if "학원" in text:
        return HagwonProvider.ACADEMY
    return HagwonProvider.OTHER


def mode_from_text(text: str | None) -> LessonMode | None:
    if not text:
        return None
    if "원격" in text or "인터넷" in text:
        return LessonMode.REMOTE
    return LessonMode.OFFLINE if "대면" in text else None


def _enum(cls, value):
    try:
        return cls(value) if value is not None else None
    except ValueError:
        return None


def build_hagwon_facts(user: dict, doc: dict[str, str], elapsed_timetable: str | None = None) -> HagwonFacts:
    """user: 사용자 진술(provider_type, lesson_mode, return_reason, period_within_one_month).
    doc: 필드 이름 → 증빙에서 확인된 원문 값. elapsed_timetable: 시간표에서 읽은 경과 교습시간(있으면)."""
    return HagwonFacts(
        provider_type=_enum(HagwonProvider, user.get("provider_type")),
        lesson_mode=_enum(LessonMode, user.get("lesson_mode")),
        return_reason=_enum(HagwonReason, user.get("return_reason")),
        period_within_one_month=user.get("period_within_one_month"),
        doc_provider_type=provider_from_text(doc.get("provider_type")),
        doc_lesson_mode=mode_from_text(doc.get("lesson_mode")),
        gym_signal=any(k in doc for k in GYM_ONLY_FIELDS),
        paid_amount=parse_amount(doc["paid_amount"]) if "paid_amount" in doc else None,
        course_start=parse_date(doc["course_start"]) if "course_start" in doc else None,
        course_end=parse_date(doc["course_end"]) if "course_end" in doc else None,
        total_lesson_hours=parse_hours(doc.get("total_lesson_hours")),
        elapsed_hours_attendance=parse_hours(doc.get("elapsed_lesson_hours")),
        elapsed_hours_timetable=parse_hours(elapsed_timetable),
        termination_requested_at=(parse_datetime(doc["termination_requested_at"])
                                  if "termination_requested_at" in doc else None),
        unable_from=parse_date(doc["unable_from"]) if "unable_from" in doc else None,
    )
