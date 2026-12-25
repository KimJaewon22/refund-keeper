"""LangGraph 조립.

흐름: ingest → mask → masking_review[사용자 확인 하드 게이트] → extract → verify_quotes → reconcile → review_extraction
        → (승인된 영역을 재확인할 수 있으면) retry_region → verify_quotes
        → (사용자가 풀 수 있는 이슈가 있으면) ask_user[interrupt] → ingest 로 재진입
        → applicability → (사용자가 풀 수 있는 사유뿐이면 ask_user, 풀 수 없는 사유가 있으면 결과로 종료) → compute → seller_formula_check → verify_result → draft → version_snapshot

체크포인터와 thread_id 는 필수다(체크포인터 없이는 interrupt/resume 이 불가능하다).
"""
from langgraph.graph import END, START, StateGraph

from refundkeeper.graph import nodes
from refundkeeper.graph.nodes import Deps
from refundkeeper.graph.state import GraphState


def build_graph(deps: Deps, checkpointer):
    if checkpointer is None:
        raise ValueError("체크포인터가 필요합니다(interrupt/resume 및 버전 보관).")
    g = StateGraph(GraphState)
    g.add_node("ingest", nodes.ingest)
    g.add_node("mask", nodes.make_mask(deps))
    g.add_node("masking_review", nodes.make_masking_review(deps))
    g.add_node("extract", nodes.make_extract(deps))
    g.add_node("cli_import", nodes.cli_import)
    g.add_node("extraction_recovery", nodes.extraction_recovery)
    g.add_node("verify_quotes", nodes.make_verify_quotes(deps))
    g.add_node("reconcile", nodes.reconcile)
    g.add_node("review_extraction", nodes.review_extraction)
    g.add_node("retry_region", nodes.make_region_retry(deps))
    g.add_node("ask_user", nodes.ask_user)
    g.add_node("applicability", nodes.applicability)
    g.add_node("compute", nodes.make_compute(deps))
    after_reconcile, after_applicability = nodes.make_routes(deps.settings)
    g.add_node("seller_formula_check", nodes.seller_formula_check)
    g.add_node("verify_result", nodes.verify_result)
    g.add_node("draft", nodes.draft)
    g.add_node("validate_drafts", nodes.validate_drafts)
    g.add_node("version_snapshot", nodes.version_snapshot)

    g.add_edge(START, "ingest")
    for a, b in [("ingest", "mask"), ("mask", "masking_review"), ("cli_import", "verify_quotes"),
                 ("verify_quotes", "reconcile"), ("reconcile", "review_extraction"), ("retry_region", "verify_quotes"),
                 ("compute", "seller_formula_check"), ("seller_formula_check", "verify_result"),
                 ("verify_result", "draft"), ("draft", "validate_drafts"), ("validate_drafts", "version_snapshot"),
                 ("version_snapshot", END),
                 ("ask_user", "ingest")]:
        g.add_edge(a, b)
    g.add_conditional_edges("masking_review", nodes.route_after_masking_review,
                            {"extract": "extract", "cli_import": "cli_import", "verify_quotes": "verify_quotes",
                             "ingest": "ingest"})
    g.add_conditional_edges("extract", lambda s: "extraction_recovery" if s.get("extraction_error") else "verify_quotes",
                            ["extraction_recovery", "verify_quotes"])
    g.add_conditional_edges("extraction_recovery", nodes.route_after_extraction_recovery,
                            ["verify_quotes", "masking_review", "extract"])
    g.add_conditional_edges("review_extraction", after_reconcile,
                            {"retry_region": "retry_region", "ask_user": "ask_user", "applicability": "applicability"})
    g.add_conditional_edges("applicability", after_applicability, {"ask_user": "ask_user", "compute": "compute"})
    return g.compile(checkpointer=checkpointer)
