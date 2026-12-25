"""사건 상태를 읽고 담당 영역 내에서 조회 도구를 선택하는 에이전트."""
from refundkeeper.assistant.model import LocalTextRouter
from refundkeeper.assistant.models import WorkerAnswer
from refundkeeper.assistant.retrieval import retrieve, retrieve_sections, terms
from refundkeeper.graph.state import Snapshot
from refundkeeper.schemas.draft import DraftKind
from refundkeeper.schemas.result import ResultKind

FIELDS = {
    "paid_amount": ("실제 결제액", ("결제", "영수증", "납부")),
    "list_price": ("정상가", ("정상가",)),
    "termination_requested_at": ("해지 요청 일시", ("요청일", "해지요청", "전송일")),
    "termination_arrived_at": ("해지 도달 일시", ("도달", "접수", "수신")),
    "first_visit": ("첫 이용일", ("첫방문", "첫이용", "첫수업")),
    "used_sessions": ("이용 횟수", ("이용횟수", "남은횟수", "이용내역")),
    "contract_refund_text": ("계약서 반환 조항", ("계약서", "조항", "약정")),
}
FIELD_STATUS = {"confirmed": "근거 확인", "conflict": "값 충돌", "missing": "자료 확인 필요",
                "user_stated": "사용자 입력"}


def evidence_agent(question: str, snapshot: Snapshot, router: LocalTextRouter | None, *,
                   fields: tuple[str, ...] = ()) -> WorkerAnswer:
    query = terms(question)
    selected = list(fields) or [name for name, (_, keywords) in FIELDS.items() if any(word in query for word in keywords)]
    if not selected and router:
        choice = router.choose("요청이 가리키는 증빙 필드를 분류한다.", question,
                               {**{k: v[0] for k, v in FIELDS.items()}, "unknown": "불분명"})
        if choice in FIELDS:
            selected.append(choice)
    if not selected:
        conditions = snapshot.result.recompute_conditions or [i.unblock for i in snapshot.issues if i.unblock]
        return WorkerAnswer(worker="evidence", status="needs_confirmation",
                            detail="\n".join(conditions) if conditions else
                            "결제액, 해지 요청·도달 일시, 이용 횟수 중 확인할 항목을 알려주세요.")
    details, evidence, unconfirmed = [], [], False
    for name in selected:
        field = getattr(snapshot.case, name)
        label = FIELDS[name][0]
        value = field.value
        if value is not None and name in {"paid_amount", "list_price"}:
            value = f"{value:,}원"
        elif name == "contract_refund_text":
            value = None  # 조항은 검증된 증빙 항목에서 보여준다.
        details.append(f"{label} · {FIELD_STATUS[field.status.value]}" + (f" · {value}" if value is not None else ""))
        evidence.extend(field.evidence)
        unconfirmed |= field.status.value != "confirmed"
    return WorkerAnswer(worker="evidence", detail="\n".join(details), evidence=evidence,
                        status="needs_confirmation" if unconfirmed else "answered")


def rules_agent(question: str, snapshot: Snapshot, router: LocalTextRouter | None, *, vector_store=None,
                sections: tuple[str, ...] = (), wants_amount: bool = False) -> WorkerAnswer:
    result = snapshot.result
    sources = retrieve_sections(question, result.rule_version, sections)
    asks_amount = wants_amount or any(phrase in terms(question) for phrase in ("환급액", "검산액", "환급얼마", "공식기준"))
    if not sources and asks_amount and result.clause in {"가목", "나목"}:
        sources = retrieve(result.clause, result.rule_version)
    reranked = vector_store.rerank(question, sources) if vector_store is not None and not sections else None
    if reranked is not None:
        sources = reranked
    elif len(sources) > 1 and router:
        # 모델은 검색 결과를 좁히는 데 쓰며, 원문이나 계산값을 작성하지 않는다.
        choice = router.choose("검색된 근거 중 질문과 가장 직접 관련된 항목을 고른다.", question,
                               {str(i): hit.section for i, hit in enumerate(sources)})
        if choice == "1":
            sources.reverse()
    lines = []
    if sources:
        titles = " · ".join(hit.section for hit in sources)
        lines.append(f"관련 근거는 {titles}입니다. 아래에서 판본과 근거 내용을 확인할 수 있습니다.")
        primary = sources[0]
        if primary.section.startswith("비고"):
            lines.append(primary.excerpt)
    if result.status == "OK" and result.amount_rounded is not None and asks_amount:
        label = "현재 가정으로 계산한 금액" if result.kind is ResultKind.ASSUMPTION_BASED else "저장된 검산액"
        lines.append(f"{label} {result.amount_rounded:,}원")
        if result.formula:
            lines.append(result.formula)
    elif result.missing_facts:
        lines.extend(result.missing_facts)
    if not sources:
        lines.append("질문과 일치하는 등록 근거를 찾지 못했습니다. 조문이나 확인하려는 항목을 알려주세요.")
    return WorkerAnswer(worker="rules", status="answered" if sources and result.status == "OK" else
                        "needs_confirmation", detail="\n".join(lines), sources=sources)


def vendor_agent(_question: str, snapshot: Snapshot, _router: LocalTextRouter | None) -> WorkerAnswer:
    seller = snapshot.seller_formula
    if seller is None:
        return WorkerAnswer(worker="vendor", status="needs_confirmation", detail="사업자 답변 증빙이 필요합니다.")
    labels = {"confirmed": "사업자 답변에 명시된 산식", "hypothesis": "금액이 일치하는 산식 가설",
              "unreproducible": "제출된 증빙으로 산식 재현 불가",
              "not_checked": "이 업종은 사업자 산식 검산을 제공하지 않음(사업자에게 산식 확인 필요)"}
    lines = [labels[seller.status]]
    if seller.amount is not None:
        lines.append(f"사업자 안내액 {seller.amount:,}원")
    if seller.stated_formula is not None:
        lines.append(seller.stated_formula)
    for candidate in seller.candidates[:2]:
        lines.append(candidate.formula)
        lines.extend(f"{label} · {value}" for label, value in candidate.inputs.items())
    return WorkerAnswer(worker="vendor", status="needs_confirmation" if seller.status in {"unreproducible", "not_checked"} else
                        "answered", detail="\n".join(lines), evidence=seller.evidence)


def draft_agent(question: str, snapshot: Snapshot, _router: LocalTextRouter | None, *,
                kinds: tuple[DraftKind, ...] = ()) -> WorkerAnswer:
    if snapshot.draft_review and not snapshot.draft_review.passed:
        return WorkerAnswer(worker="drafts", status="needs_confirmation",
                            detail="초안 검증이 보류되었습니다. " +
                            " ".join(dict.fromkeys(item.message for item in snapshot.draft_review.findings)))
    query = terms(question)
    selected = set(kinds)
    if not selected:
        if any(word in query for word in ("1372", "상담", "사건요약")):
            selected.add(DraftKind.CONSULT_SUMMARY_1372)
        if any(word in query for word in ("요청문", "판매자", "사업자")):
            selected.add(DraftKind.SELLER_REQUEST)
        if "내용증명" in query:
            selected.add(DraftKind.CERTIFIED_MAIL)
        if any(word in query for word in ("피해구제", "소비자원")):
            selected.add(DraftKind.KCA_RELIEF_PREP)
    drafts = [draft for draft in snapshot.drafts if not selected or draft.kind in selected]
    return WorkerAnswer(worker="drafts", status="answered" if drafts else "needs_confirmation",
                        detail=f"사건 버전 {snapshot.version}의 초안입니다." if drafts else
                        "이 버전에 저장된 초안이 없습니다.", drafts=drafts)
