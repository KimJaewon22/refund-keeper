"""그래프 실행 도우미: thread_id 로 사건 하나의 흐름을 시작·재개·갱신한다."""
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langgraph.types import Command

from refundkeeper.extract.vlm import ExtractionChoice
from refundkeeper.graph.state import UserReply

if TYPE_CHECKING:
    from refundkeeper.persistence import CaseStore


@dataclass
class RunOutcome:
    status: str                       # interrupted | completed
    interrupt: dict | None            # interrupted 일 때 사용자에게 보여줄 payload(보류 사유)
    values: dict[str, Any]            # 현재 상태 값


class CaseRunner:
    def __init__(self, graph, store: "CaseStore | None" = None):
        self.graph = graph
        self.store = store

    @staticmethod
    def _cfg(thread_id: str) -> dict:
        if not thread_id:
            raise ValueError("thread_id 는 필수입니다.")
        return {"configurable": {"thread_id": thread_id}}

    def _outcome(self, thread_id: str, result: dict) -> RunOutcome:
        snap = self.graph.get_state(self._cfg(thread_id))
        intr = result.get("__interrupt__")
        outcome = RunOutcome(status="interrupted" if intr else "completed",
                             interrupt=intr[0].value if intr else None, values=dict(snap.values))
        if self.store is not None:
            self.store.save(case_id=outcome.values["case_id"], thread_id=thread_id, status=outcome.status,
                            history=outcome.values.get("history", []), event_log=outcome.values.get("events", []))
        return outcome

    def get(self, thread_id: str) -> RunOutcome:
        """현재 체크포인트를 읽고 앱 DB 반영을 재시도한다."""
        snap = self.graph.get_state(self._cfg(thread_id))
        if not snap.values:
            raise KeyError(thread_id)
        return self._outcome(thread_id, {"__interrupt__": snap.interrupts})

    def start(self, thread_id: str, case_id: str, reply: UserReply, *,
              extraction: ExtractionChoice | None = None) -> RunOutcome:
        initial = {"case_id": case_id, "incoming": reply}
        if extraction is not None:
            initial["extraction"] = extraction
        result = self.graph.invoke(initial, self._cfg(thread_id))
        return self._outcome(thread_id, result)

    def resume(self, thread_id: str, reply: UserReply) -> RunOutcome:
        """interrupt 된 thread 를 사용자 응답으로 재개한다."""
        result = self.graph.invoke(Command(resume=reply.model_dump(mode="json")), self._cfg(thread_id))
        return self._outcome(thread_id, result)

    def update(self, thread_id: str, reply: UserReply) -> RunOutcome:
        """완료된 thread 에 증빙/값 변경을 반영해 다시 계산한다(이전 결과는 history 에 버전으로 남는다)."""
        result = self.graph.invoke({"incoming": reply}, self._cfg(thread_id))
        return self._outcome(thread_id, result)
