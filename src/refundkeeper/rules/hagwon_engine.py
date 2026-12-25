"""학원·교습소 제한 범위 환급 판단(학원법 시행령 별표 4). 계산은 hagwon_annex4 의 순수 함수만 쓴다(LLM 금지).

지원 범위: 학원·교습소의 (가) 교습기간 1개월 이내 본인 수강 포기(교습 시작 전 전액 / 총 교습시간 1/3·1/2 구간),
(나) 제1호의2·제2호 교습 제공 불가 일할계산. 독서실·1개월 초과·원격교습·개인과외교습자·학습자 격리(제1호)·
적용 여부가 불확실한 계약은 금액을 내지 않고 안내한다. 법률 전문가 검토 전이며 법적 결론이 아니다.

판정: COMPLETE(공식 기준 계산값) / HOLD(정보·기준 부족: 질문 또는 가정별 참고 금액) / GUIDANCE(범위 밖·적용 불확실, 금액 없음).
"""
from decimal import Decimal

from pydantic import ValidationError

from refundkeeper.config import Settings
from refundkeeper.rules.hagwon_annex4 import HagwonInputs, Reason, calculate_annex4
from refundkeeper.schemas.hagwon import (HagwonFacts, HagwonOutcome, HagwonProvider, HagwonReason, LessonMode)
from refundkeeper.schemas.result import ResultKind

RULE_VERSION = "2026-10-01"
EXPERT_NOTE = "학원법 시행령 별표 4를 코드로 옮긴 값입니다. 법률 전문가 검토를 거치지 않았으며 법적 판단이 아닙니다."

_OUT_OF_SCOPE = {
    HagwonProvider.STUDY_ROOM: ("STUDY_ROOM_OUT_OF_SCOPE", "독서실은 반환 기준이 달라 이번 지원 범위 밖입니다."),
    HagwonProvider.PRIVATE_TUTOR: ("PRIVATE_TUTOR_OUT_OF_SCOPE", "개인과외교습자는 이번 지원 범위 밖입니다."),
    HagwonProvider.OTHER: ("LAW_APPLICABILITY_UNCERTAIN",
                           "학원·교습소로 등록된 곳인지 확인되지 않아 학원법 반환 기준이 적용되는지 불확실합니다."),
}
_FIELD_LABELS = {
    "paid_amount": "납부한 교습비", "course_start": "교습 시작일", "course_end": "교습 종료일",
    "total_lesson_hours": "총 교습시간", "elapsed_lesson_hours": "경과한 교습시간(출석부 또는 시간표)",
    "termination_requested_at": "수강 포기(환불 요청) 일시", "unable_from": "교습을 제공할 수 없게 된 날",
    "provider_type": "시설 구분(학원·교습소 등)", "return_reason": "반환 사유", "period_within_one_month": "교습기간이 1개월 이내인지",
}


def _scope_checks(f: HagwonFacts) -> HagwonOutcome | None:
    # 증빙에 헬스장 계약 필드만 있고 학원 시설 구분이 읽히지 않으면 업종 입력이 맞는지 먼저 묻는다.
    if f.gym_signal and f.doc_provider_type is None:
        return HagwonOutcome(decision="GUIDANCE", hold_reasons=["INDUSTRY_MISMATCH"], messages=[
            "학원으로 선택하셨지만 올려 주신 증빙은 헬스장·이용권 계약으로 보입니다. 업종을 확인해 주세요."])
    codes, messages = [], []
    for provider in (f.provider_type, f.doc_provider_type):
        if provider in _OUT_OF_SCOPE and _OUT_OF_SCOPE[provider][0] not in codes:
            codes.append(_OUT_OF_SCOPE[provider][0])
            messages.append(_OUT_OF_SCOPE[provider][1])
    if LessonMode.REMOTE in (f.lesson_mode, f.doc_lesson_mode):
        codes.append("REMOTE_LESSON_OUT_OF_SCOPE")
        messages.append("원격교습은 실제 수강한 부분을 빼는 기준이라 이번 지원 범위 밖입니다.")
    if f.return_reason is HagwonReason.ISOLATION:
        codes.append("ISOLATION_OUT_OF_SCOPE")
        messages.append("학습자 격리(제1호) 사유는 이번 지원 범위 밖입니다.")
    if f.return_reason is HagwonReason.LEARNER_WITHDRAWAL and f.period_within_one_month is False:
        codes.append("OVER_ONE_MONTH_OUT_OF_SCOPE")
        messages.append("교습기간이 1개월을 넘는 경우는 월별 교습비 입력이 필요해 이번 지원 범위 밖입니다.")
    if codes:
        return HagwonOutcome(decision="GUIDANCE", hold_reasons=codes, messages=messages)
    return None


def _not_started(f: HagwonFacts) -> bool:
    return bool(f.termination_requested_at and f.course_start and f.termination_requested_at.date() < f.course_start)


def _missing(f: HagwonFacts) -> list[str]:
    need: list[str] = []
    if f.provider_type is None and f.doc_provider_type is None:
        need.append("provider_type")
    if f.return_reason is None:
        need.append("return_reason")
    if f.period_within_one_month is None and f.return_reason is HagwonReason.LEARNER_WITHDRAWAL:
        need.append("period_within_one_month")
    for name in ("paid_amount", "course_start", "course_end", "termination_requested_at"):
        if getattr(f, name) is None:
            need.append(name)
    if f.return_reason is HagwonReason.PROVIDER_UNABLE and f.unable_from is None:
        need.append("unable_from")
    if f.return_reason is HagwonReason.LEARNER_WITHDRAWAL and not _not_started(f):
        if f.total_lesson_hours is None:
            need.append("total_lesson_hours")
        if f.elapsed_hours_attendance is None and f.elapsed_hours_timetable is None:
            need.append("elapsed_lesson_hours")
    return need


def _hold(missing: list[str], code: str | None = None, extra: list[str] | None = None) -> HagwonOutcome:
    labels = ", ".join(_FIELD_LABELS.get(m, m) for m in missing)
    msgs = ([f"계산에 필요한 정보가 부족합니다: {labels}. 증빙을 보완하거나 알려 주세요."] if missing else []) + (extra or [])
    return HagwonOutcome(decision="HOLD", hold_reasons=[code] if code else [], missing=missing, messages=msgs)


def _compute(f: HagwonFacts, settings: Settings, elapsed_hours: Decimal | None):
    paid = f.paid_amount
    if f.return_reason is HagwonReason.PROVIDER_UNABLE:
        days = (f.course_end - f.course_start).days + (1 if settings.day_count_policy == "inclusive_end" else 0)
        inp = HagwonInputs(paid=paid, reason=Reason.PROVIDER_UNABLE, period_days=days,
                           elapsed_days=(f.unable_from - f.course_start).days)
    elif _not_started(f):
        inp = HagwonInputs(paid=paid, reason=Reason.LEARNER_WITHDRAWAL, started=False)
    else:
        inp = HagwonInputs(paid=paid, reason=Reason.LEARNER_WITHDRAWAL, started=True, over_one_month=False,
                           total_lesson_hours=f.total_lesson_hours, elapsed_lesson_hours=elapsed_hours)
    return calculate_annex4(inp, rounding=settings.rounding(), rounding_mode_name=settings.rounding_mode,
                            rule_version=RULE_VERSION, kind=ResultKind.OFFICIAL_APPLICABLE)


def evaluate_hagwon_refund(f: HagwonFacts, settings: Settings) -> HagwonOutcome:
    scope = _scope_checks(f)
    if scope:
        return scope
    missing = _missing(f)
    if missing:
        return _hold(missing)
    if f.course_end < f.course_start:
        return _hold(["course_end"], "DATE_ORDER_CONFLICT", ["교습 종료일이 시작일보다 앞서 있습니다. 날짜를 확인해 주세요."])
    span = (f.course_end - f.course_start).days + 1
    if f.return_reason is HagwonReason.LEARNER_WITHDRAWAL and f.period_within_one_month and span > 31:
        return _hold([], "PERIOD_LENGTH_CONFLICT", ["1개월 이내라고 하셨지만 계약서의 교습 기간은 31일을 넘습니다. 기간을 확인해 주세요."])
    if f.return_reason is HagwonReason.PROVIDER_UNABLE and f.unable_from < f.course_start:
        return _hold(["unable_from"], "DATE_ORDER_CONFLICT", ["교습을 제공할 수 없게 된 날이 교습 시작일보다 앞서 있습니다. 날짜를 확인해 주세요."])
    started_withdrawal = f.return_reason is HagwonReason.LEARNER_WITHDRAWAL and not _not_started(f)
    if started_withdrawal and f.termination_requested_at.date() == f.course_start \
            and not (f.elapsed_hours_attendance or f.elapsed_hours_timetable):
        return _hold([], "START_DAY_UNCERTAIN", ["교습 시작일에 포기하셔서 교습 시작 전인지 후인지 확인이 필요합니다."])

    if started_withdrawal:
        bases = {"attendance_basis": f.elapsed_hours_attendance, "timetable_basis": f.elapsed_hours_timetable}
    else:
        bases = {"": None}
    results = {}
    for label, hours in bases.items():
        if label and hours is None:
            continue
        try:
            results[label] = _compute(f, settings, hours)
        except (ValidationError, ValueError):
            return HagwonOutcome(decision="HOLD", hold_reasons=["INCONSISTENT_INPUT"], messages=[
                "계산 입력이 서로 맞지 않아 금액을 계산하지 않았습니다. 경과 교습시간이 총 교습시간보다 크지 않은지 등 증빙을 확인해 주세요."])
    unsure = [r for r in results.values() if r.status == "NEEDS_CONFIRMATION"]
    if unsure:
        code = "BAND_BOUNDARY_UNDETERMINED" if unsure[0].policy_variants else "AMOUNT_NEEDS_CONFIRMATION"
        return HagwonOutcome(decision="HOLD", hold_reasons=[code], messages=list(unsure[0].missing_facts), result=unsure[0])
    if len({r.amount_exact for r in results.values()}) > 1:
        return HagwonOutcome(
            decision="HOLD", hold_reasons=["ELAPSED_BASIS_UNCERTAIN"],
            messages=["경과한 교습시간을 출석 기준으로 볼지 시간표 기준으로 볼지에 따라 금액이 달라져 확정하지 않았습니다. 기준별 참고 금액만 보여 드립니다."],
            reference_amounts={k: r.amount_exact for k, r in results.items()})
    result = results.get("attendance_basis") or next(iter(results.values()))
    if len(results) > 1:
        result.notes.append("경과 교습시간을 출석 기준·시간표 기준으로 각각 계산했으나 같은 금액입니다.")
    elif started_withdrawal:
        used = "출석부" if "attendance_basis" in results else "시간표"
        result.notes.append(f"경과 교습시간은 {used} 값을 썼습니다. 법령은 '경과된 교습시간'이라고만 하여 기준 확인이 필요합니다.")
    result.notes.append(EXPERT_NOTE)
    return HagwonOutcome(decision="COMPLETE", result=result)
