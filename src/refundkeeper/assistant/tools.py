"""후속 질문에서 쓸 수 있는 읽기 전용 도구 목록. 사건을 바꾸거나 외부로 보내는 도구는 없다."""
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from refundkeeper.assistant.models import Worker, WorkerAnswer
from refundkeeper.graph.state import Snapshot

ToolName = Literal["law_search", "case_facts", "seller_compare", "draft_lookup", "missing_evidence"]
ToolStatus = Literal["found", "insufficient", "needs_user", "failed"]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(max_length=300)


class LawSearchInput(_Input):
    sections: tuple[str, ...] = Field(default=(), max_length=5)
    wants_amount: bool = False


class CaseFactsInput(_Input):
    fields: tuple[str, ...] = Field(default=(), max_length=4)


class SellerInput(_Input):
    pass


class DraftInput(_Input):
    kinds: tuple[str, ...] = Field(default=(), max_length=4)


class MissingInput(_Input):
    pass


TOOLS: dict[str, tuple[type[_Input], str]] = {
    "law_search": (LawSearchInput, "법령 검색"),
    "case_facts": (CaseFactsInput, "사건 사실 조회"),
    "seller_compare": (SellerInput, "사업자 공제 비교"),
    "draft_lookup": (DraftInput, "초안 조회"),
    "missing_evidence": (MissingInput, "부족한 증빙 조회"),
}
WORKER_TOOL: dict[Worker, str] = {"rules": "law_search", "evidence": "case_facts", "vendor": "seller_compare",
                                  "drafts": "draft_lookup"}


class ToolResult(BaseModel):
    tool: ToolName
    status: ToolStatus
    answer: WorkerAnswer | None = None


def run_tool(name: str, arguments: dict, read: Callable[[_Input], WorkerAnswer]) -> ToolResult:
    """목록에 있는 도구만, 입력 스키마를 통과한 때만 실행한다. read 는 조회 함수다."""
    schema, _ = TOOLS[name]
    answer = read(schema.model_validate(arguments))
    status = "found" if answer.status == "answered" else "insufficient"
    return ToolResult(tool=name, status=status, answer=answer)


def missing_question(snapshot: Snapshot) -> str | None:
    """금액을 확정하지 못했을 때 물어볼 사실 한 가지(저장된 사건의 보류 사유에서만)."""
    for issue in snapshot.issues:
        if issue.blocking:
            return issue.unblock or issue.message
    result = snapshot.result
    if result.status != "OK":
        for items in (result.recompute_conditions, result.missing_facts):
            if items:
                return items[0]
    return None
