"""후속 요청에 대한 공개 스키마."""
from typing import Literal

from pydantic import BaseModel, Field

from refundkeeper.assistant.retrieval import SourceHit
from refundkeeper.schemas.draft import Draft
from refundkeeper.schemas.field import Evidence

Worker = Literal["evidence", "rules", "vendor", "drafts"]
FollowupStage = Literal["routing", "confirmation", "explanation", "synthesis", "judge", "plain"]


class ModelTrace(BaseModel):
    stage: FollowupStage
    provider: Literal["codex", "claude"]
    model: str
    outcome: str
    worker: Worker | None = None


class FollowupRequest(BaseModel):
    question: str = Field(min_length=1, max_length=300, pattern=r"\S")
    version: int | None = Field(default=None, ge=1)


class WorkerAnswer(BaseModel):
    worker: Worker
    detail: str
    status: Literal["answered", "needs_confirmation"]
    sources: list[SourceHit] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    drafts: list[Draft] = Field(default_factory=list)
    explanation_mode: Literal["template", "subscription"] = "template"


class FollowupResponse(BaseModel):
    version: int | None = None
    answers: list[WorkerAnswer] = Field(default_factory=list)
    failed_workers: list[Worker] = Field(default_factory=list)
    message: str = ""
    summary: str = ""
    mode: Literal["template", "local", "subscription", "mixed"] = "template"
    model_trace: list[ModelTrace] = Field(default_factory=list)
