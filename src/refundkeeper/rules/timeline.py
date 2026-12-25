"""환급 일정·기한 타임라인. 날짜는 DeadlineInfo(코드 계산)에서만 가져오고 모델은 날짜를 만들지 않는다.

- 모든 날짜 항목에 가정 문구를 붙인다. 확정 기한처럼 보이지 않게 label 에 "(가정 포함)"을 둔다.
- 후속 행동 후보는 사용자가 직접 하는 일이다. 법정 기한이 아니며 "참고일"만 표시한다.
TODO(법령 해석 필요): 영업일 정의·지연이자 일수·해지 요청일 대 도달일은 legal-open-items.md 4·5항 참고.
"""
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from refundkeeper.rules.deadline import DeadlineInfo

BASIS_LABELS = {"requested_at": "해지 요청일", "arrived_at": "해지 도달일"}
CONFIRM_MARK = "확인 필요"

EventKind = Literal["reason_date", "legal_due", "interest_start", "user_reply", "action"]


class TimelineEvent(BaseModel):
    key: str                      # 같은 입력에서 항상 같은 값(.ics UID 재현용)
    kind: EventKind
    basis: str | None = None      # requested_at | arrived_at
    day: date | None = None       # None: 날짜 없는 행동 후보
    label: str
    note: str = ""
    assumptions: list[str] = Field(default_factory=list)
    legal_deadline: bool = False  # 법정 기한(가정 포함)인지, 참고일인지


class Timeline(BaseModel):
    events: list[TimelineEvent] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _actions(due: date, basis: str, assumptions: list[str], certified_mail: bool, consultation_guided: bool) -> list[TimelineEvent]:
    after = due + timedelta(days=1)
    out = [TimelineEvent(
        key=f"{basis}:action:request", kind="action", basis=basis, label="판매자에게 환급 요청문 보내기",
        note="발송은 직접 하세요. 법정 기한이 아닌 안내입니다.", assumptions=assumptions)]
    if certified_mail:
        out.append(TimelineEvent(
            key=f"{basis}:action:certified", kind="action", basis=basis, day=after,
            label="내용증명 보내기 검토(참고일)", note="기한이 지나도 환급이 없을 때 선택합니다. 직접 발송하세요.",
            assumptions=assumptions))
    out.append(TimelineEvent(
        key=f"{basis}:action:kca", kind="action", basis=basis, day=after,
        label="한국소비자원 상담·피해구제 준비(참고일)" + ("" if not consultation_guided else " — 상담 안내 받음"),
        note="기한이 지나도 환급이 없을 때 선택합니다. 신청은 직접 하세요.", assumptions=assumptions))
    return out


def build_timeline(deadlines: dict[str, DeadlineInfo], *, certified_mail: bool = False,
                   consultation_guided: bool = False) -> Timeline:
    tl = Timeline()
    for basis, info in deadlines.items():
        name = BASIS_LABELS.get(basis, basis)
        if info.status != "OK" or info.legal_due_date is None:
            tl.notes.append(f"{name} 기준 타임라인은 표시하지 않았습니다: {' '.join(info.reasons)}".strip())
            continue
        a = [f"{name}을 반환사유 발생일로 본 계산입니다. 요청일·도달일 중 어느 쪽이 맞는지는 미결이라 {CONFIRM_MARK}.",
             *info.assumptions]
        due = info.legal_due_date
        if info.reason_date:
            tl.events.append(TimelineEvent(key=f"{basis}:reason", kind="reason_date", basis=basis, day=info.reason_date,
                                           label=f"{name}(반환사유 발생일 기준)", assumptions=a))
        tl.events.append(TimelineEvent(key=f"{basis}:due", kind="legal_due", basis=basis, day=due, legal_deadline=True,
                                       label=f"{name} 기준 환급 기한(가정 포함)", assumptions=a))
        tl.events.append(TimelineEvent(key=f"{basis}:interest", kind="interest_start", basis=basis,
                                       day=due + timedelta(days=1), label="지연이자 시작일(가정 포함)", assumptions=a))
        tl.events += _actions(due, basis, a, certified_mail, consultation_guided)
        if info.user_requested_reply_date:
            tl.events.append(TimelineEvent(key=f"{basis}:reply", kind="user_reply", basis=basis,
                                           day=info.user_requested_reply_date, label="내가 요청한 회신일",
                                           note="법정 기한과 별개입니다.", assumptions=[]))
    tl.events.sort(key=lambda e: (e.day is None, e.day or date.max, e.key))
    return tl
