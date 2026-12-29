"""검증 에이전트가 재추출 에이전트에 전달하는 근거 위치와 작업 결과."""
from typing import Literal

from pydantic import BaseModel, Field

MAX_ROUNDS = 2


class RepairTarget(BaseModel):
    field: str
    reason: Literal["missing", "quote_unverified"]
    doc_id: str
    page: int = Field(ge=1)
    line: int = Field(ge=0)
    bbox: tuple[int, int, int, int]

    @property
    def key(self) -> tuple:
        return self.field, self.doc_id, self.page, self.line


class ExtractionHandoff(BaseModel):
    sender: Literal["verification", "extraction"]
    receiver: Literal["extraction", "verification", "supervisor"]
    status: Literal["requested", "candidate", "no_candidate", "verified", "needs_confirmation"]
    round: int = Field(ge=1, le=MAX_ROUNDS)
    target: RepairTarget
