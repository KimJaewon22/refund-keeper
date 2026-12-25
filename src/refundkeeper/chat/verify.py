"""후보 인용문 검증: 마스킹된 원문에 실제로 있는 인용만 통과시키고, 위치와 시각은 코드가 계산한다.

- 비교는 공백·NFC 정규화 후 부분 문자열 일치다. 구두점은 무시하지 않는다(채팅은 구두점이 의미를 바꾸기도 함).
- 찾으면 원문 좌표(start,end)를 코드가 붙인다. 모델이 준 위치는 받지 않는다.
- 요청 시각은 인용 문자열을 코드 파서가 읽을 수 있을 때만 값을 가진다(모델이 날짜를 만들지 않는다).
"""
import re
import unicodedata
from datetime import datetime

from refundkeeper.chat.schema import CandidateKind, ChatCandidate, VerifiedCandidate

# 날짜+시각이 모두 적힌 형식만 읽는다. "오전 10:32" 처럼 날짜가 없으면 None(사용자 확인).
_DATETIME = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})\.?\s*(?:(오전|오후)\s*)?(\d{1,2}):(\d{2})")


def _squash(text: str) -> tuple[str, list[int]]:
    """공백 제거 + NFC. 각 글자가 원문 어느 위치에서 왔는지 함께 돌려준다."""
    out, origin = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFC", ch):
            if not c.isspace():
                out.append(c)
                origin.append(i)
    return "".join(out), origin


def locate(quote: str, text: str) -> tuple[int, int] | None:
    q, _ = _squash(quote)
    if not q:
        return None
    flat, origin = _squash(text)
    i = flat.find(q)
    if i < 0:
        return None
    return origin[i], origin[i + len(q) - 1] + 1


def parse_requested_at(quote: str) -> datetime | None:
    m = _DATETIME.search(quote)
    if not m:
        return None
    year, month, day, ampm, hour, minute = m.groups()
    h = int(hour)
    if ampm == "오후" and h < 12:
        h += 12
    if ampm == "오전" and h == 12:
        h = 0
    try:
        return datetime(int(year), int(month), int(day), h, int(minute))
    except ValueError:
        return None


def verify_candidates(candidates: list[ChatCandidate], masked_text: str, source: str) -> tuple[list[VerifiedCandidate], int]:
    """(검증을 통과한 후보, 버린 수). 같은 위치·종류의 중복은 합친다."""
    kept: list[VerifiedCandidate] = []
    seen: set[tuple] = set()
    discarded = 0
    for c in candidates:
        span = locate(c.quote, masked_text)
        if span is None:
            discarded += 1
            continue
        key = (c.kind, span, c.strength, c.deduction)
        if key in seen:
            continue
        seen.add(key)
        quote = masked_text[span[0]:span[1]]       # 모델이 준 문자열이 아니라 원문 그대로를 보관한다
        kept.append(VerifiedCandidate(
            kind=c.kind, quote=quote, start=span[0], end=span[1], strength=c.strength, deduction=c.deduction,
            requested_at=parse_requested_at(quote) if c.kind is CandidateKind.CANCEL_REQUEST_TIME else None,
            source=source))
    return kept, discarded
