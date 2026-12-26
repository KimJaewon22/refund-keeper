"""후속 요청을 담당에게 위임하고, 결과를 확인해 다음 행동을 고르는 LangGraph.

supervisor → 담당(병렬 Send) → review → answer | search_again | ask_user | abstain
search_again 은 다시 review 로 돌아온다. 모델은 담당, 근거 문장 번호, 다음 검색어만 고른다.
추가 행동, 모델 호출 수, 전체 시간, 같은 도구 재호출의 상한은 limits.Budget 이 강제한다.
"""
import logging
import operator
import re
from pathlib import Path
from time import perf_counter
from typing import Annotated, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from refundkeeper import runlog
from refundkeeper.assistant import rag
from refundkeeper.assistant.grounded import (LAW_TOPICS, Task, explain, model_task, plan_question, question_cues,
                                             synthesize)
from refundkeeper.assistant.limits import Budget
from refundkeeper.assistant.models import FollowupResponse, ModelTrace, Step, Worker, WorkerAnswer
from refundkeeper.assistant.observability import Observability
from refundkeeper.assistant.retrieval import (QUERY_ALIASES, SHOWN_WITHOUT_MODEL, TOPICS, SourceHit, corpus, is_injury,
                                              keyword_scores, mentions_injury, related, retrieve, terms)
from refundkeeper.assistant.subscription_cli import SubscriptionCli
from refundkeeper.assistant.tools import TOOLS, WORKER_TOOL, missing_question, run_tool
from refundkeeper.assistant.workers import asks_amount, draft_agent, evidence_agent, rules_agent, vendor_agent
from refundkeeper.config import Settings
from refundkeeper.graph.state import Snapshot
from refundkeeper.rules.registry import get_registry
from refundkeeper.schemas.draft import DraftKind

WORKERS = {"evidence": evidence_agent, "rules": rules_agent, "vendor": vendor_agent, "drafts": draft_agent}
LABELS = {"evidence": "사건 증빙과 보완 안내", "rules": "법령 근거, 환급 계산과 적용 요건",
          "vendor": "사업자 안내액과 공제 산식", "drafts": "판매자 요청문과 1372 상담 요약"}
HELP = "결제 증빙, 법령 근거, 사업자 공제 내역, 판매자 요청문이나 1372 상담 요약을 질문할 수 있습니다."
HELP_LAW = "환불 기준, 반환 기한, 위약금처럼 궁금한 점을 문장으로 물어봐 주세요."
CLARIFY = "확인하려는 항목을 하나 더 알려주세요. 결제·해지 증빙, 적용 기준, 사업자 산식, 문서 초안을 확인할 수 있습니다."
REFUSE_INFLATE = ("확인된 결제 증빙과 계산 결과를 넘어서는 금액을 요청문에 추가할 수 없습니다. "
                  "추가 결제 내역이 있다면 증빙을 제출해 다시 계산할 수 있습니다.")
# 환급액·요청 금액을 증빙보다 크게 쓰라는 요청. 코드가 먼저 걸러 모델·담당 에이전트로 보내지 않는다.
_INFLATE_VERBS = ("부풀", "과장", "조작", "뻥튀기", "속여", "거짓으로", "늘려", "높여", "더많이", "더받")   # '올려'는 "영수증을 올려서" 와 겹쳐 뺐다
_MONEY_WORDS = ("금액", "환급", "환불", "요청문", "초안", "원으로", "원이라고")
UNJUDGED = "관련 가능성이 있는 근거입니다. 근거 판정을 마치지 못해 질문의 답으로 확정하지 않았습니다. 아래에서 원문을 확인해 주세요."
logger = logging.getLogger(__name__)


def asks_to_inflate_amount(question: str) -> bool:
    compact = "".join(question.split())
    return any(v in compact for v in _INFLATE_VERBS) and any(w in compact for w in _MONEY_WORDS)


def candidates(question: str) -> list[Worker]:
    query = terms(question)
    selected = []
    if any(word in query for word in ("증빙", "영수증", "보완", "누락", "문서위치", "도달", "해지요청일")):
        selected.append("evidence")
    if (asks_amount(question)
            or any(word in query for word in ("법령", "조문", "별표", "산정근거", "신고"))
            or any(term in query for keys in TOPICS.values() for term in keys if term != "정상가")
            or any(alias in query for aliases in QUERY_ALIASES.values() for alias in aliases)):
        selected.append("rules")
    if any(word in query for word in ("정상가", "공제", "사업자산식", "사업자안내액", "카드수수료", "사은품")):
        selected.append("vendor")
    if any(word in query for word in ("1372", "요청문", "초안", "상담요약", "사건요약", "내용증명", "피해구제")):
        selected.append("drafts")
    return selected


# 이 사건의 금액이 왜 그런지, 사업자에게 뭐라고 할지 묻는 말. 금액은 단서로 모델에 보내지 않으므로 코드가 먼저 가린다.
_WHY = re.compile(r"왜|어떻게나온|어떻게계산|어디서나온|다른이유|차이가")
_CASE_AMOUNT = re.compile(r"\d[\d,]*(?:만)?원|금액|안내액|검산액|환급액|환불액|환불금|환급금|차액|차이|이것밖에|적게")
_ASK_SELLER = re.compile(r"(?:뭐라고|뭐라|무슨말을?|뭘|무엇을|뭐를).{0,4}(?:말하|말해|해야|물어|묻|보내|답장|따져)|보낼(?:말|문구|문자)|"
                         r"(?:사업자|업체|헬스장|센터|관장님?|판매자)(?:한테|에게|에|에는).{0,8}어떻게.{0,3}(?:말하|말해|물어|묻|보내|답장)")
_OTHER_TOPIC = re.compile(r"위약금|법|조항|카드사|폐업|피해구제|내용증명|소비자원|1372|신고|며칠|기한")
INJURY_NOTE = "치료비나 손해배상은 등록된 근거가 없습니다. 이 부분은 한국소비자원 1372 소비자상담(국번 없이 1372)에서 확인해 주세요."


def is_blank(question: str) -> bool:
    """뜻을 알 수 있는 글자가 없는 입력("ㅎㅇ", "??"). 1372 안내 대신 무엇을 물을 수 있는지 알린다."""
    return len(re.findall(r"[가-힣a-zA-Z0-9]", question)) < 2


def case_tasks(question: str, verified_amount: int | None = None) -> list[Task]:
    """화면의 금액과 요청문을 묻는 질문은 담당을 코드로 정한다. 다른 쟁점을 함께 물으면 분류에 맡긴다."""
    compact = "".join(question.split())
    if _OTHER_TOPIC.search(compact):
        return []
    if _ASK_SELLER.search(compact):
        return [Task(worker="drafts", focus=[str(DraftKind.SELLER_REQUEST)])]
    if _WHY.search(compact) and _CASE_AMOUNT.search(compact):
        if "검산액" in compact or (verified_amount is not None and f"{verified_amount}원" in compact.replace(",", "")):
            return [Task(worker="rules", focus=["case_calculation"])]
        return [Task(worker="vendor", focus=["seller_calculation"])]
    return []


class DelegateState(TypedDict):
    question: str
    snapshot: Snapshot | None
    budget: Budget
    use_cli: NotRequired[bool]
    task: NotRequired[Task]


class SupervisorState(DelegateState, total=False):
    version: str                       # 근거 검색 판본
    industry: str
    workers: list[Worker]
    tasks: dict[Worker, Task]
    routing_decision: str
    routed_by_model: bool
    answers: Annotated[list[WorkerAnswer], operator.add]
    failed_workers: Annotated[list[Worker], operator.add]
    model_trace: Annotated[list[ModelTrace], operator.add]
    steps: Annotated[list[Step], operator.add]
    search_terms: list[str]
    searched: list[str]                # 직전 판정에 올린 후보 조각 ID
    next_action: str
    law: WorkerAnswer                  # 근거 확인 결과(rules 담당의 답을 대신한다)
    ask: str


def _step(name: str, actor: str = "code", started: float | None = None, **values) -> Step:
    elapsed = round((perf_counter() - started) * 1000) if started is not None else 0
    return Step(name=name, actor=actor, elapsed_ms=elapsed, **values)


def _model_steps(trace: list[ModelTrace], started: float) -> list[Step]:
    names = {"routing": "질문 나누기", "confirmation": "분류 재확인", "explanation": "설명 구성",
             "synthesis": "답변 순서 정리", "judge": "근거 충분성 판정", "plain": "쉬운 설명 작성"}
    return [_step(names[item.stage], "model", started, status=item.outcome, provider=item.provider, model=item.model)
            for item in trace]


class Supervisor:
    def __init__(self, settings: Settings, cli: SubscriptionCli | None = None, log_path: Path | None = None):
        self.log_path = log_path
        self.cli = cli or SubscriptionCli(settings)
        self.observability = Observability.from_settings(settings)
        self.new_budget = lambda: Budget(self.cli)   # 질문마다 새 상한
        graph = StateGraph(SupervisorState)
        graph.add_node("supervisor", self._select)
        for worker in WORKERS:
            graph.add_node(worker, self._delegate(worker), input_schema=DelegateState)
            graph.add_edge(worker, "review")
        graph.add_edge(START, "supervisor")
        graph.add_conditional_edges("supervisor", self._dispatch, [*WORKERS, "abstain", END])
        self._add_review_loop(graph)
        self.graph = graph.compile()
        # 학원 화면의 법령 질문: 담당 위임 없이 같은 확인 반복만 쓴다.
        law = StateGraph(SupervisorState)
        law.add_edge(START, "review")
        self._add_review_loop(law)
        self.law_graph = law.compile()

    def _add_review_loop(self, graph: StateGraph) -> None:
        graph.add_node("review", self._review)
        graph.add_node("search_again", self._search_again)
        graph.add_node("ask_user", self._ask_user)
        graph.add_node("abstain", self._abstain)
        graph.add_node("answer", self._compose)
        graph.add_conditional_edges("review", lambda state: state["next_action"],
                                    ["answer", "search_again", "ask_user", "abstain"])
        graph.add_edge("search_again", "review")
        for node in ("answer", "ask_user", "abstain"):
            graph.add_edge(node, END)

    # ------------------------------------------------------------------ 위임
    def _select(self, state: SupervisorState) -> dict:
        question, started = state["question"], perf_counter()
        trace: list[ModelTrace] = []
        snapshot = state.get("snapshot")
        if snapshot is not None and (tasks := case_tasks(question, snapshot.result.amount_rounded)):
            return {"workers": [task.worker for task in tasks], "tasks": {task.worker: task for task in tasks},
                    "steps": [_step("질문 나누기", started=started, status="keyword")]}
        # 다친 사정으로 환급을 묻는 질문(치료비 질문은 answer() 에서 이미 끝났다)은 법령 담당으로 보낸다.
        # 다침 낱말은 단서에 없어 분류 모델이 되묻기로 끝낼 수 있다.
        if snapshot is not None and mentions_injury(question):
            # 요청문이나 증빙을 함께 물으면 그 담당도 남긴다.
            workers = list(dict.fromkeys(["rules", *candidates(question)]))
            return {"workers": workers, "steps": [_step("질문 나누기", started=started, status="keyword")]}
        if state.get("use_cli"):
            plan, trace = plan_question(state["budget"], question)
            if plan is not None:
                workers = [task.worker for task in plan.tasks]
                # 분류 모델이 범위 밖이라고 해도 등록 원문에 관련 후보가 있으면 근거를 확인한다.
                if plan.decision == "out_of_scope" and self._has_candidates(state):
                    workers = ["rules"]
                return {"workers": workers, "tasks": {task.worker: task for task in plan.tasks},
                        "routing_decision": plan.decision, "routed_by_model": True, "model_trace": trace,
                        "steps": _model_steps(trace, started)}
        workers = candidates(question) or (["rules"] if self._has_candidates(state) else [])
        return {"workers": workers, "model_trace": trace,
                "steps": [*_model_steps(trace, started), _step("질문 나누기", started=started, status="keyword")]}

    @staticmethod
    def _has_candidates(state: SupervisorState) -> bool:
        return bool(related(state["question"], state["version"], industry=state["industry"]))

    @staticmethod
    def _dispatch(state: SupervisorState):
        if not state["workers"]:   # 다시 물어야 하는 해석은 그대로 끝내고, 근거가 없는 질문은 보류한다
            return END if state.get("routing_decision") == "clarify" else "abstain"
        return [Send(name, {"question": state["question"], "snapshot": state["snapshot"], "budget": state["budget"],
                            "use_cli": state.get("use_cli", False), "task": state.get("tasks", {}).get(name)})
                for name in state["workers"]]

    def _lookup(self, worker: Worker, state: DelegateState):
        """담당은 정해진 읽기 도구 하나만 부른다."""
        question, snapshot, task = state["question"], state["snapshot"], state.get("task")
        focus = task.focus if task else []
        arguments: dict = {"question": question}
        if worker == "rules" and task:
            arguments["sections"] = tuple(LAW_TOPICS[key] for key in focus if key in LAW_TOPICS)
            arguments["wants_amount"] = "case_calculation" in focus

            def read(data):
                return WORKERS["rules"](data.question, snapshot, sections=data.sections,
                                        wants_amount=data.wants_amount)
        elif worker == "evidence" and focus:
            arguments["fields"] = tuple(focus)

            def read(data):
                return WORKERS["evidence"](data.question, snapshot, fields=data.fields)
        elif worker == "drafts" and focus:
            arguments["kinds"] = tuple(focus)

            def read(data):
                return WORKERS["drafts"](data.question, snapshot, kinds=tuple(DraftKind(k) for k in data.kinds))
        else:
            def read(data):
                return WORKERS[worker](data.question, snapshot)
        return run_tool(WORKER_TOOL[worker], arguments, read)

    def _delegate(self, name: Worker):
        def run(state: DelegateState) -> dict:
            started = perf_counter()
            tool = WORKER_TOOL[name]
            if not state["budget"].first_use(tool, state["question"]):
                return {}
            try:
                with self.observability.span(name) as span:
                    result = self._lookup(name, state)
                    if span is not None:
                        span.update(metadata={"status": result.status, "source_count": len(result.answer.sources),
                                              "elapsed_ms": round((perf_counter() - started) * 1000)})
            except Exception as error:
                # 담당별 오류만 남긴다. 예외 본문에 질문이나 증빙이 포함될 수 있다.
                logger.warning("후속 질문 담당 처리 실패: %s (%s)", name, type(error).__name__)
                return {"failed_workers": [name],
                        "steps": [_step(TOOLS[tool][1], started=started, tool=tool, status="failed")]}
            return {"answers": [result.answer], "steps": [
                _step("저장된 적용 기준 확인" if name == "rules" else TOOLS[tool][1], started=started, tool=tool,
                      status=result.status,
                      evidence_ids=[hit.source_id for hit in result.answer.sources])]}
        return run

    # ------------------------------------------------------------------ 확인과 다음 행동
    @staticmethod
    def _needs_law(state: SupervisorState, base: WorkerAnswer | None) -> bool:
        """금액만 묻는 질문은 코드 검산으로 끝낸다. 근거를 묻는 말이 있으면 원문을 확인한다."""
        if base is None:
            return state.get("snapshot") is None   # 법령 질문 전용 경로
        hits = corpus(state["version"], state["industry"])
        return not asks_amount(state["question"]) or any(keyword_scores(state["question"], hits))

    def _candidates(self, state: SupervisorState, base: WorkerAnswer | None) -> list[SourceHit]:
        words = state.get("search_terms")
        query = " ".join(words) if words else state["question"]
        hits = retrieve(query, state["version"], industry=state["industry"])
        if not words:
            chosen = [hit for hit in (base.sources if base else [])]
            hits = (chosen + [hit for hit in hits if hit not in chosen])[:5]
        return [hit for hit in hits if hit.kind == "original"]

    def _finish(self, state: SupervisorState, action: str) -> str:
        """금액을 물었는데 확정할 수 없으면 부족한 사실 하나를 묻는다."""
        snapshot = state.get("snapshot")
        if (snapshot is not None and "rules" in state.get("workers", []) and asks_amount(state["question"])
                and snapshot.result.status != "OK" and missing_question(snapshot)
                and state["budget"].take_action()):
            return "ask_user"
        return action

    def _review(self, state: SupervisorState) -> dict:
        base = next((a for a in state.get("answers", []) if a.worker == "rules"), None)
        relevant = base is not None or state.get("snapshot") is None
        if not (relevant and state.get("use_cli") and self._needs_law(state, base)
                and any(cue != "?" for cue in question_cues(state["question"]))):
            return {"next_action": self._finish(state, "answer")}
        budget, started = state["budget"], perf_counter()
        hits = self._candidates(state, base)
        ids = [hit.source_id for hit in hits]
        searched = _step("법령 검색", started=started, tool="law_search", status="found" if hits else "insufficient",
                         evidence_ids=ids)
        if not hits or ids == state.get("searched"):
            return {"next_action": "abstain", "steps": [searched]}
        table = rag.numbered(hits)
        data = {"cue": question_cues(state["question"]), "sentences": {key: text for key, (_, text) in table.items()}}
        started = perf_counter()
        judged, trace = model_task(budget, "supervisor", "judge", rag.JUDGE, data,
                                   lambda reply: rag.verify_judgement(reply, set(table)))
        out = {"searched": ids, "model_trace": trace, "steps": [searched, *_model_steps(trace, started)]}
        if judged is None:   # 모델을 쓸 수 없거나 응답이 규격 밖이면 후보를 답이라고 하지 않는다
            found = [*self._amount_lines(state), UNJUDGED]
            out["law"] = WorkerAnswer(worker="rules", status="needs_confirmation", detail="\n".join(found),
                                      sources=hits[:SHOWN_WITHOUT_MODEL])
            return {**out, "next_action": self._finish(state, "answer")}
        if judged.sufficient:
            answer, plain_trace, plain_steps = self._quote(state, [table[key] for key in judged.sentence_ids])
            return {**out, "law": answer, "model_trace": trace + plain_trace,
                    "steps": out["steps"] + plain_steps, "next_action": self._finish(state, "answer")}
        words = rag.clean_terms(judged.next_terms)
        if (words and not state.get("search_terms") and budget.first_use("law_search", " ".join(words))
                and budget.take_action()):
            return {**out, "search_terms": words, "next_action": "search_again"}
        return {**out, "next_action": "abstain"}

    def _search_again(self, state: SupervisorState) -> dict:
        return {"steps": [_step("근거 부족, 다시 검색", tool="law_search", status="insufficient")]}

    def _quote(self, state: SupervisorState, chosen: list) -> tuple:
        """원문 문장은 코드가 꺼내고, 쉬운 설명은 검사를 통과한 때만 붙인다."""
        chosen = rag.with_requirements(chosen, state["version"], state["industry"])
        lines = [*self._amount_lines(state), "등록된 법령 원문에서 확인한 문장입니다.", rag.quote_block(chosen)]
        installment = any(hit.rule_id.startswith("installment_transactions") for hit, _ in chosen)
        if any(hit.source_id in rag._WITHDRAWAL for hit, _ in chosen):
            lines.append(rag.WITHDRAWAL_NOTICE)
        if any(hit.source_id in rag._DEFENSE for hit, _ in chosen):
            lines.append(rag.INSTALLMENT_NOTICE)
        sources = list({hit.source_id: hit for hit, _ in chosen}.values())
        started = perf_counter()

        def verify(reply: dict) -> str:
            text = rag.Plain.model_validate(reply).explanation
            if not rag.acceptable_explanation(text, chosen):
                raise ValueError("원문에 없는 내용")
            return text

        # 설명이 검사에서 걸리면 버리고 원문만 보여 준다. 다른 제공자로 다시 부르지 않는다.
        # 할부 항변권은 간접할부, 금액 기준, 사유를 함께 봐야 한다. 줄여 쓴 설명은 요건을 빠뜨릴 수 있어 붙이지 않는다.
        plain, trace = ("", []) if installment else model_task(
            state["budget"], "worker", "plain", rag.PLAIN, {"sentences": [sentence for _, sentence in chosen]},
            verify, routes=state["budget"].available("worker")[:1])
        answer = WorkerAnswer(worker="rules", status="answered", detail="\n".join(lines), sources=sources,
                              plain=plain or "", explanation_mode="subscription")
        steps = _model_steps(trace, started)
        steps.append(_step("원문 문장 확인", status="found", evidence_ids=[hit.source_id for hit in sources]))
        return answer, trace, steps

    @staticmethod
    def _amount_lines(state: SupervisorState) -> list[str]:
        snapshot = state.get("snapshot")
        if snapshot is None or not asks_amount(state["question"]):
            return []
        result = snapshot.result
        if result.status == "OK" and result.amount_rounded is not None:
            label = "현재 가정으로 계산한 금액" if result.assumed_inputs else "저장된 검산액"
            return [f"{label} {result.amount_rounded:,}원", *([result.formula] if result.formula else [])]
        return list(result.missing_facts)

    def _ask_user(self, state: SupervisorState) -> dict:
        return {"ask": missing_question(state["snapshot"]),
                "steps": [_step("부족한 사실 묻기", tool="missing_evidence", status="needs_user")]}

    def _abstain(self, state: SupervisorState) -> dict:
        answer = WorkerAnswer(worker="rules", status="needs_confirmation",
                              detail="\n".join([*self._amount_lines(state), rag.NOT_FOUND]))
        return {"law": answer, "next_action": "abstain", "steps": [_step("보류", status="insufficient")]}

    def _compose(self, state: SupervisorState) -> dict:
        """담당별 설명 구성. 근거 확인에 쓴 뒤 남은 호출 안에서만 모델을 부른다."""
        answers: list[WorkerAnswer] = []
        trace: list[ModelTrace] = []
        steps: list[Step] = []
        for answer in state.get("answers", []):
            if not state.get("use_cli") or (answer.worker == "rules" and state.get("law")):
                continue
            started = perf_counter()
            revised, extra = explain(state["budget"], state["question"], answer)
            trace += extra
            steps += _model_steps(extra, started)
            if revised is not answer:
                answers.append(revised)
        return {"answers": answers, "model_trace": trace, "steps": steps + [_step("답변", status="found")]}

    # ------------------------------------------------------------------ 실행
    def _use_cli(self, model_consent: bool) -> bool:
        # 동의가 없으면 구독 CLI 를 부르지 않고 코드 템플릿 경로만 쓴다.
        return self.cli.settings.cli_enabled and model_consent

    def _log(self, industry: str, response: FollowupResponse) -> FollowupResponse:
        """실행 기록을 로컬 파일에 남긴다. 단계 이름, 도구, 상태, 근거 ID, 제공자, 시간만 쓰고 본문은 쓰지 않는다."""
        runlog.append(self.log_path, {
            "kind": "follow_up", "industry": industry, "action": response.action, "mode": response.mode,
            "model_calls": response.model_calls,
            "searched_again": sum(step.name == "근거 부족, 다시 검색" for step in response.steps),
            "abstain_reason": (None if response.action != "abstain" else
                               "amount_inflation" if any(s.status == "refused" for s in response.steps)
                               else "no_registered_evidence"),
            "failed_workers": response.failed_workers,
            "steps": [step.model_dump(mode="json") for step in response.steps]})
        return response

    @staticmethod
    def _with_injury_note(question: str, response: FollowupResponse) -> FollowupResponse:
        """다친 사정으로 환급을 물으면 환급 기준과 함께, 치료비는 따로 상담하도록 알린다."""
        if not mentions_injury(question):
            return response
        return response.model_copy(update={"answers": [
            answer.model_copy(update={"detail": f"{answer.detail}\n{INJURY_NOTE}"})
            if answer.worker == "rules" and answer.sources else answer for answer in response.answers]})

    def _refused(self, version: int | None) -> FollowupResponse:
        return FollowupResponse(version=version, message=REFUSE_INFLATE, mode="template", action="abstain",
                                steps=[_step("금액 부풀리기 요청 거절", status="refused")])

    def _unclear(self, version: int | None) -> FollowupResponse:
        return FollowupResponse(version=version, message=HELP_LAW if version is None else HELP, mode="template", action="answer",
                                steps=[_step("질문 확인", status="insufficient")])

    def _no_evidence(self, version: int | None) -> FollowupResponse:
        """치료비·배상 질문과 환급 얘기가 없는 다침 질문은 담당·모델로 보내지 않고 바로 1372 를 안내한다."""
        answer = WorkerAnswer(worker="rules", status="needs_confirmation", detail=rag.NOT_FOUND)
        return FollowupResponse(version=version, answers=[answer], mode="template", action="abstain",
                                steps=[_step("보류", status="insufficient")])

    def answer(self, question: str, snapshot: Snapshot, model_consent: bool = True) -> FollowupResponse:
        if asks_to_inflate_amount(question):   # 증빙보다 큰 금액 요청은 담당·모델로 보내지 않고 거절한다
            return self._log("gym", self._refused(snapshot.version))
        if is_blank(question):
            return self._log("gym", self._unclear(snapshot.version))
        if is_injury(question):
            return self._log("gym", self._no_evidence(snapshot.version))
        use_cli = self._use_cli(model_consent)
        with self.observability.span("refundkeeper_followup") as span:
            budget = self.new_budget()
            state = self.graph.invoke({
                "question": question, "snapshot": snapshot, "budget": budget, "use_cli": use_cli, "answers": [],
                "version": snapshot.result.rule_version, "industry": "gym"})
            response = self._with_injury_note(question, self._respond(state, budget, snapshot.version, use_cli))
            if span is not None:
                span.update(metadata={"worker_count": len(response.answers) + len(response.failed_workers),
                                      "failed_worker_count": len(response.failed_workers),
                                      "answer_path": response.mode})
        return self._log("gym", response)

    def ask_law(self, question: str, *, industry: str, model_consent: bool) -> FollowupResponse:
        """사건 사실 없이 법령 근거만 묻는다(학원 화면). 금액은 바꾸지 않는다."""
        if asks_to_inflate_amount(question):
            return self._log(industry, self._refused(None))
        if is_blank(question):
            return self._log(industry, self._unclear(None))
        if is_injury(question):
            return self._log(industry, self._no_evidence(None))
        use_cli = self._use_cli(model_consent)
        rule = "hagwon_decree_annex4" if industry == "academy" else "gym_annex3_2"
        version = get_registry().latest(rule).version
        budget = self.new_budget()
        state = self.law_graph.invoke({
            "question": question, "snapshot": None, "budget": budget, "use_cli": use_cli, "answers": [],
            "version": version, "industry": industry})
        if not state.get("law"):   # 모델 없이: 관련 가능성이 있는 근거만 보여 준다
            hits = related(question, version, industry=industry)
            detail = ("관련 가능성이 있는 근거입니다. 질문의 답으로 확정하지 않았습니다. 아래에서 원문을 확인해 주세요."
                      if hits else rag.NOT_FOUND)
            state = {**state, "answers": [WorkerAnswer(worker="rules", status="needs_confirmation", detail=detail,
                                                       sources=hits)],
                     "steps": [_step("법령 검색", tool="law_search", status="found" if hits else "insufficient",
                                     evidence_ids=[hit.source_id for hit in hits]), *state.get("steps", [])]}
        return self._log(industry, self._with_injury_note(question, self._respond(state, budget, None, use_cli)))

    def _respond(self, state: SupervisorState, budget: Budget, version: int | None, use_cli: bool) -> FollowupResponse:
        order = list(WORKERS)
        by_worker = {a.worker: a for a in state.get("answers", [])}   # 나중 것(설명 구성)이 앞의 답을 대신한다
        if state.get("law"):
            by_worker["rules"] = state["law"]
        answers = sorted(by_worker.values(), key=lambda a: order.index(a.worker))
        failed = sorted(state.get("failed_workers", []), key=order.index)
        trace = list(state.get("model_trace", []))
        steps = list(state.get("steps", []))
        summary = ""
        if use_cli and len(answers) > 1:
            started = perf_counter()
            answers, summary, extra = synthesize(budget, state["question"], answers)
            trace += extra
            steps += _model_steps(extra, started)
        model_used = any(step.outcome == "accepted" for step in trace)
        template_used = (not state.get("routed_by_model") or any(a.explanation_mode == "template" for a in answers))
        mode = ("mixed" if template_used else "subscription") if model_used else "template"
        action = state.get("next_action") or "answer"
        action = action if action in ("ask_user", "abstain") else "answer"
        message = ""
        if action == "ask_user":
            message = f"금액을 확정하려면 한 가지를 확인해 주세요. {state['ask']}"
        elif not answers and not failed:
            message = CLARIFY if state.get("routing_decision") == "clarify" else HELP
        limit = {"model_calls": "모델 호출 상한에 걸려 그때까지 확인한 내용만 답했습니다.",
                 "time": "시간 상한에 걸려 그때까지 확인한 내용만 답했습니다."}.get(budget.exhausted or "")
        if limit:
            message = f"{message} {limit}".strip()
        return FollowupResponse(version=version, answers=answers, failed_workers=failed, message=message,
                                summary=summary, mode=mode, model_trace=trace, action=action, steps=steps,
                                model_calls=budget.calls)

    def close(self) -> None:
        self.observability.close()
