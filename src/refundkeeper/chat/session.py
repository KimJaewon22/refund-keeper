"""채팅 후보 세션: 후보에 id 를 붙이고, 사용자가 '확인'한 값만 사건 입력으로 바꾼다.

- 확인 전 후보는 사건·계산·타임라인에 영향을 주지 않는다(이 모듈은 사건을 건드리지 않고 UserReply 용 값만 만든다).
- 사건에 들어갈 수 있는 값은 해지 요청 시각(termination_requested_at) 하나뿐이다. 해지 도달일은 후보 제시까지만 한다
  (schema.ARRIVAL_DATE_POLICY, legal-open-items.md 5항 미결). 사업자 제안·거절·공제 언급은 사건 값이 아니라 메모다.
- 날짜·시각은 코드 파서(verify.parse_requested_at)가 읽은 값만 쓴다. 모델·사용자 문장에서 새로 만들지 않는다.
결정(2026-11-24): 후보 세션은 서버 메모리에만 둔다(원문·마스킹 원문 비저장, 후보와 마스킹된 인용문만). 재시작 시 사라진다.
영속화·보존 기간은 두지 않는다. 사용자가 확인한 값만 사건 버전(스냅샷)에 남는다. 바꾸려면 사용자와 다시 논의.
  후보·확인 기록을 사건 DB에 영속화할지, 보존 기간을 얼마로 할지는 사용자 확인이 필요하다.
결정(2026-11-24): 입력 길이 상한 MAX_CHAT_CHARS 는 20,000자로 유지한다(필요하면 설정값으로 승격).
"""
import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, Field

from refundkeeper.chat.schema import CandidateKind, ChatExtraction, VerifiedCandidate

MAX_CHAT_CHARS = 20_000      # 결정: 유지
TARGET_FIELD = "termination_requested_at"


class ChatConfirmError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def masked_fingerprint(masked_text: str) -> str:
    """사용자가 본 마스킹 미리보기의 지문. 이 지문이 일치할 때만 모델 경로로 보낸다."""
    return hashlib.sha256(masked_text.encode()).hexdigest()[:16]


class ChatEntry(BaseModel):
    id: str
    candidate: VerifiedCandidate
    paired_intent: str | None = None       # cancel_request_time 이 속한 줄의 해지 의사 후보 id
    confirmed: bool = False
    applicable: bool = False               # 확인하면 사건 입력(해지 요청 시각)으로 반영되는 후보인가


class ChatSession(BaseModel):
    engine: str
    notes: list[str] = Field(default_factory=list)
    masking_summary: dict[str, int] = Field(default_factory=dict)
    discarded: int = 0
    entries: list[ChatEntry] = Field(default_factory=list)


def build_session(extraction: ChatExtraction) -> ChatSession:
    text = extraction.masked_text
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)

    def line_of(pos: int) -> int:
        return max(i for i, s in enumerate(starts) if s <= pos)

    entries = [ChatEntry(id=f"c{i + 1}", candidate=c) for i, c in enumerate(extraction.candidates)]
    intents = [e for e in entries if e.candidate.kind is CandidateKind.CANCEL_INTENT]
    for e in entries:
        c = e.candidate
        if c.kind is CandidateKind.CANCEL_REQUEST_TIME:
            same = [i for i in intents if line_of(i.candidate.start) == line_of(c.start)]
            e.paired_intent = same[0].id if same else None
            e.applicable = c.requested_at is not None
    return ChatSession(engine=extraction.engine, notes=list(extraction.notes), masking_summary=extraction.masking_summary,
                       discarded=extraction.discarded, entries=entries)


def confirm_candidate(session: ChatSession, candidate_id: str, current_field_status: str | None) -> dict[str, str]:
    """후보를 확인 처리하고, 사건에 반영할 field_values 를 돌려준다(없으면 빈 dict). 반영 불가면 ChatConfirmError."""
    entry = next((e for e in session.entries if e.id == candidate_id), None)
    if entry is None:
        raise ChatConfirmError(404, "후보를 찾을 수 없습니다.")
    c = entry.candidate
    if c.kind is not CandidateKind.CANCEL_REQUEST_TIME:
        entry.confirmed = True                 # 의사·제안·거절·공제 언급: 확인 표시만 한다(사건 값 아님)
        return {}
    requested_at: datetime | None = c.requested_at
    if requested_at is None:
        raise ChatConfirmError(422, "대화에서 날짜와 시각을 모두 읽지 못했습니다. 해지 요청 시각을 직접 입력해 주세요.")
    paired = next((e for e in session.entries if e.id == entry.paired_intent), None)
    if paired is None:
        raise ChatConfirmError(409, "해지 의사 후보와 짝이 없는 시각은 사건에 반영하지 않습니다.")
    if not paired.confirmed:
        # 모델이 '명확'이라 해도 전체 해지인지(부분 해지·문의가 아닌지)는 사용자가 한 번 확인해야 시각을 쓸 수 있다.
        raise ChatConfirmError(409, "이 시각과 짝인 해지 의사 문장이 계약 전체를 끝내려는 말이 맞는지 먼저 확인해 주세요.")
    if current_field_status == "confirmed":
        raise ChatConfirmError(409, "증빙으로 확인된 해지 요청 시각이 있어 대화 값으로 덮어쓰지 않습니다.")
    entry.confirmed = True
    return {TARGET_FIELD: requested_at.strftime("%Y-%m-%d %H:%M")}
