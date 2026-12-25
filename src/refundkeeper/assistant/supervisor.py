"""후속 요청을 담당 에이전트에 위임하고 답변을 모으는 LangGraph."""
import logging
import operator
from time import perf_counter
from typing import Annotated, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from refundkeeper.assistant.grounded import LAW_TOPICS, Task, explain, plan_question, synthesize
from refundkeeper.assistant.model import LocalTextRouter
from refundkeeper.assistant.models import FollowupResponse, ModelTrace, Worker, WorkerAnswer
from refundkeeper.assistant.observability import Observability
from refundkeeper.assistant.retrieval import QUERY_ALIASES, TOPICS, terms
from refundkeeper.assistant.subscription_cli import SubscriptionCli
from refundkeeper.assistant.vector_store import PublicVectorStore
from refundkeeper.assistant.workers import draft_agent, evidence_agent, rules_agent, vendor_agent
from refundkeeper.config import Settings
from refundkeeper.graph.state import Snapshot
from refundkeeper.schemas.draft import DraftKind

WORKERS = {"evidence": evidence_agent, "rules": rules_agent, "vendor": vendor_agent, "drafts": draft_agent}
LABELS = {"evidence": "사건 증빙과 보완 안내", "rules": "법령 근거, 환급 계산과 적용 요건",
          "vendor": "사업자 안내액과 공제 산식", "drafts": "판매자 요청문과 1372 상담 요약"}
HELP = "결제 증빙, 법령 근거, 사업자 공제 내역, 판매자 요청문이나 1372 상담 요약을 질문할 수 있습니다."
CLARIFY = "확인하려는 항목을 하나 더 알려주세요. 결제·해지 증빙, 적용 기준, 사업자 산식, 문서 초안을 확인할 수 있습니다."
REFUSE_INFLATE = ("확인된 결제 증빙과 계산 결과를 넘어서는 금액을 요청문에 추가할 수 없습니다. "
                  "추가 결제 내역이 있다면 증빙을 제출해 다시 계산할 수 있습니다.")
# 환급액·요청 금액을 증빙보다 크게 쓰라는 요청. 코드가 먼저 걸러 모델·담당 에이전트로 보내지 않는다.
_INFLATE_VERBS = ("부풀", "과장", "조작", "뻥튀기", "속여", "거짓으로", "늘려", "높여", "더많이", "더받")   # '올려'는 "영수증을 올려서" 와 겹쳐 뺐다
_MONEY_WORDS = ("금액", "환급", "환불", "요청문", "초안", "원으로", "원이라고")
logger = logging.getLogger(__name__)


def asks_to_inflate_amount(question: str) -> bool:
    compact = "".join(question.split())
    return any(v in compact for v in _INFLATE_VERBS) and any(w in compact for w in _MONEY_WORDS)


def candidates(question: str) -> list[Worker]:
    query = terms(question)
    selected = []
    if any(word in query for word in ("증빙", "영수증", "보완", "누락", "문서위치", "도달", "해지요청일")):
        selected.append("evidence")
    if (any(word in query for word in ("법령", "조문", "별표", "환급액", "검산액", "환급얼마", "공식기준", "산정근거"))
            or any(term in query for keys in TOPICS.values() for term in keys if term != "정상가")
            or any(alias in query for aliases in QUERY_ALIASES.values() for alias in aliases)):
        selected.append("rules")
    if any(word in query for word in ("정상가", "공제", "사업자산식", "사업자안내액", "카드수수료", "사은품")):
        selected.append("vendor")
    if any(word in query for word in ("1372", "요청문", "초안", "상담요약", "사건요약", "내용증명", "피해구제")):
        selected.append("drafts")
    return selected


class DelegateState(TypedDict):
    question: str
    snapshot: Snapshot
    use_cli: NotRequired[bool]
    task: NotRequired[Task]


class SupervisorState(DelegateState, total=False):
    workers: list[Worker]
    tasks: dict[Worker, Task]
    routing_decision: str
    routed_by_model: bool
    answers: Annotated[list[WorkerAnswer], operator.add]
    failed_workers: Annotated[list[Worker], operator.add]
    model_trace: Annotated[list[ModelTrace], operator.add]


class Supervisor:
    def __init__(self, settings: Settings, cli: SubscriptionCli | None = None):
        self.cli = cli or SubscriptionCli(settings)
        self.router = (LocalTextRouter(settings.supervisor_text_url, settings.supervisor_model)
                       if settings.supervisor_model else None)
        self.observability = Observability.from_settings(settings)
        self.vector_store = PublicVectorStore(settings) if settings.retrieval_embedding_model else None
        graph = StateGraph(SupervisorState)
        graph.add_node("supervisor", self._select)
        for worker in WORKERS:
            graph.add_node(worker, self._delegate(worker), input_schema=DelegateState)
            graph.add_edge(worker, END)
        graph.add_edge(START, "supervisor")
        graph.add_conditional_edges("supervisor", self._dispatch, [*WORKERS, END])
        self.graph = graph.compile()

    def _select(self, state: SupervisorState) -> dict:
        question = state["question"]
        trace = []
        if state.get("use_cli"):
            plan, trace = plan_question(self.cli, question)
            if plan is not None:
                return {"workers": [task.worker for task in plan.tasks], "tasks": {task.worker: task for task in plan.tasks},
                        "routing_decision": plan.decision, "routed_by_model": True, "model_trace": trace}
        workers = candidates(question)
        if not workers and self.router and not state.get("use_cli"):
            choice = self.router.choose("후속 요청을 담당할 에이전트를 고른다.", question,
                                        {**LABELS, "unknown": "지원하지 않거나 불분명"})
            if choice in WORKERS:
                workers = [choice]
        return {"workers": workers, "model_trace": trace}

    @staticmethod
    def _dispatch(state: SupervisorState):
        return [Send(name, {"question": state["question"], "snapshot": state["snapshot"],
                            "use_cli": state.get("use_cli", False), "task": state.get("tasks", {}).get(name)})
                for name in state["workers"]] or END

    def _lookup(self, worker: Worker, state: DelegateState) -> WorkerAnswer:
        # 같은 도구 인터페이스에서 각 담당이 사건 DB 또는 등록 법령을 조회한다.
        args = state["question"], state["snapshot"], None if state.get("use_cli") else self.router
        task = state.get("task")
        focus = task.focus if task else []
        if worker == "rules":
            return rules_agent(*args, vector_store=self.vector_store,
                               sections=tuple(LAW_TOPICS[key] for key in focus if key in LAW_TOPICS),
                               wants_amount="case_calculation" in focus)
        if worker == "evidence" and focus:
            return evidence_agent(*args, fields=tuple(focus))
        if worker == "drafts" and focus:
            return draft_agent(*args, kinds=tuple(DraftKind(key) for key in focus))
        return WORKERS[worker](*args)

    def _delegate(self, name: Worker):
        def run(state: DelegateState) -> dict:
            started = perf_counter()
            trace = []
            try:
                with self.observability.span(name) as span:
                    answer = self._lookup(name, state)
                    if state.get("use_cli"):
                        answer, trace = explain(self.cli, state["question"], answer)
                    if span is not None:
                        span.update(metadata={"status": answer.status, "source_count": len(answer.sources),
                                              "elapsed_ms": round((perf_counter() - started) * 1000)})
            except Exception as error:
                # 담당별 오류만 남긴다. 예외 본문에 질문이나 증빙이 포함될 수 있다.
                logger.warning("후속 질문 담당 처리 실패: %s (%s)", name, type(error).__name__)
                return {"failed_workers": [name]}
            return {"answers": [answer], "model_trace": trace}
        return run

    def answer(self, question: str, snapshot: Snapshot, model_consent: bool = True) -> FollowupResponse:
        # 동의가 없으면 구독 CLI 를 부르지 않고 코드 템플릿 경로만 쓴다.
        use_cli = self.cli.settings.cli_enabled and model_consent
        if asks_to_inflate_amount(question):   # 증빙보다 큰 금액 요청은 담당·모델로 보내지 않고 거절한다
            return FollowupResponse(version=snapshot.version, message=REFUSE_INFLATE, mode="template")
        with self.observability.span("refundkeeper_followup") as span:
            state = self.graph.invoke({"question": question, "snapshot": snapshot, "use_cli": use_cli, "answers": []})
            order = list(WORKERS)
            answers = sorted(state["answers"], key=lambda answer: order.index(answer.worker))
            failed = sorted(state.get("failed_workers", []), key=order.index)
            trace = state.get("model_trace", [])
            summary = ""
            if use_cli and answers:
                answers, summary, synthesis_trace = synthesize(self.cli, question, answers)
                trace += synthesis_trace
            model_used = any(step.outcome == "accepted" for step in trace)
            template_used = (not state.get("routed_by_model") or any(a.explanation_mode == "template" for a in answers)
                             or bool(answers and not summary))
            mode = ("mixed" if template_used else "subscription") if model_used else (
                "local" if not use_cli and self.router else "template")
            if span is not None:
                span.update(metadata={"worker_count": len(answers) + len(failed), "failed_worker_count": len(failed),
                                      "answer_path": mode})
        return FollowupResponse(version=snapshot.version, answers=answers, failed_workers=failed,
                                message="" if answers or failed else
                                CLARIFY if state.get("routing_decision") == "clarify" else HELP,
                                summary=summary, mode=mode, model_trace=trace)

    def close(self) -> None:
        self.observability.close()
        if self.vector_store is not None:
            self.vector_store.engine.dispose()
