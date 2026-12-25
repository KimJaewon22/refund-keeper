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


class Step(BaseModel):
    """처리 과정 한 단계. 질문, 증빙, 금액은 담지 않는다."""
    name: str
    actor: Literal["model", "code"] = "code"
    tool: str | None = None
    status: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    elapsed_ms: int = 0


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
    plain: str = ""          # 검사를 통과한 AI의 쉬운 설명. 비어 있으면 원문만 보여 준다.


class FollowupResponse(BaseModel):
    version: int | None = None
    answers: list[WorkerAnswer] = Field(default_factory=list)
    failed_workers: list[Worker] = Field(default_factory=list)
    message: str = ""
    summary: str = ""
    mode: Literal["template", "local", "subscription", "mixed"] = "template"
    model_trace: list[ModelTrace] = Field(default_factory=list)
    action: Literal["answer", "ask_user", "abstain"] = "answer"
    steps: list[Step] = Field(default_factory=list)
    model_calls: int = 0
