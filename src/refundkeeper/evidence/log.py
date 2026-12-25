"""증빙 추가·교체 이력. 사건 이벤트로 남기고 시간순으로 조회한다.

기록 대상은 증빙 추가·교체 사실뿐이다. 마스킹 확인 게이트는 이 기록과 무관하게 그대로 적용된다
(이력이 있다고 마스킹 승인이 생략되지 않는다).
"""
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel


class EvidenceLogEntry(BaseModel):
    seq: int                                  # 사건 내 순번(같은 시각이어도 순서 보장)
    at: str                                   # ISO 8601 UTC
    action: Literal["added", "replaced"]
    doc_id: str
    kind: str
    pages: int


def make_entry(seq: int, action: Literal["added", "replaced"], doc_id: str, kind: str, pages: int,
               now: datetime | None = None) -> EvidenceLogEntry:
    at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return EvidenceLogEntry(seq=seq, at=at, action=action, doc_id=doc_id, kind=kind, pages=pages)


def chronological(entries: list[EvidenceLogEntry]) -> list[EvidenceLogEntry]:
    return sorted(entries, key=lambda e: (e.at, e.seq))
