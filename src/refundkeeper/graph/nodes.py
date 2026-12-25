"""LangGraph 노드. 각 노드는 상태 일부를 돌려주는 함수다.

재개(resume) 안전성
- interrupt() 를 쓰는 노드(ask_user)는 재개 시 노드 처음부터 다시 실행된다. 그래서 interrupt 이전에는
  순수한 payload 조립만 하고, OCR·VLM 호출·파일 쓰기 같은 부작용은 전부 별도 노드(mask, extract)에 둔다.
- 별도 노드들은 체크포인트된 뒤에는 재개 시 다시 실행되지 않는다. 또 처리할 문서(pending_doc_ids)만 처리하므로
  증빙을 추가해도 이미 처리한 문서의 OCR/VLM 을 다시 부르지 않는다.
"""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from langgraph.types import interrupt

from refundkeeper.assistant.subscription_cli import CliFailure, Route, SubscriptionCli
from refundkeeper.config import Settings
from refundkeeper.drafts.render import make_drafts
from refundkeeper.drafts.validate import review_drafts
from refundkeeper.extract.clauses import review_contract_pages
from refundkeeper.extract.masking import MaskingReport, masking_fingerprint
from refundkeeper.extract.ocr import OcrEngine
from refundkeeper.extract.payment_date import find_payment_dates, payment_ambiguities
from refundkeeper.extract.ollama import OllamaUnavailable, OllamaVlm
from refundkeeper.extract.pipeline import (
    PARSERS, VerifiedDocument, build_case, build_verified_case, is_masked_image_of, masked_text_of, ocr_and_mask_docs,
    verify_items,
)
from refundkeeper.extract.field_semantics import check_doc_kind
from refundkeeper.extract.prompts import PageText, build_request
from refundkeeper.extract.promotions import SCANNED_KINDS, detect_promotions
from refundkeeper.extract.special_conditions import find_special_condition_candidates
from refundkeeper.extract.quotes import locate_quote
from refundkeeper.extract.repair import ExtractionHandoff, MAX_ROUNDS, MAX_TARGETS_PER_ROUND, RepairTarget, find_target
from refundkeeper.extract.subscription_vlm import ApprovedCliVlm
from refundkeeper.extract.vlm import (
    ExtractionChoice, GatedVlm, MaskingNotConfirmed, RawExtraction, VlmAdapter, cli_model_label, require_masking,
)
from refundkeeper.graph.state import GraphState, Issue, Snapshot, UserFacts, UserReply
from refundkeeper.rules.applicability import ApplicabilityFacts, Industry, ReturnReason, check_applicability
from refundkeeper.evidence.log import EvidenceLogEntry, make_entry
from refundkeeper.rules.deadline import build_deadline_info
from refundkeeper.rules.engine import CalcFacts, evaluate_gym_refund, mark_assumptions
from refundkeeper.rules.gym_annex3_2 import PENALTY_RATE, RULE_ID, PeriodType
from refundkeeper.rules.promotion_plan import plan_promotions
from refundkeeper.rules.registry import get_registry
from refundkeeper.schemas.case import ArrivalGrade, Case
from refundkeeper.schemas.field import Field, FieldStatus
from refundkeeper.schemas.promotion import Promotion, PromotionType
from refundkeeper.schemas.result import Applicability, ResultKind, RuleResult
from refundkeeper.schemas.review import RefundTermsReview
from refundkeeper.seller_formula.check import check_seller
from refundkeeper.seller_formula.contract import contract_reference

ARRIVAL_CHOICES = {
    ArrivalGrade.BUSINESS_ACK: "사업자가 접수·수신을 확인한 답변(문자·메일·문서)을 추가",
    ArrivalGrade.MESSAGE_RECORD: "문자·카톡 등 전송 기록 캡처를 추가",
    ArrivalGrade.REGISTERED_MAIL: "내용증명 등 도달 증명 우편 서류를 추가",
    ArrivalGrade.USER_STATEMENT: "도달 시각을 직접 입력(증빙 없음 → 가정 입력으로 표시됨)",
}

# 계산에 꼭 필요한 입력(기간제/횟수제별). 라벨은 화면·질문 문구에 쓴다.
FIELD_LABELS = {
    "paid_amount": "결제 증빙(영수증)상의 결제 금액",
    "contract_start": "이용기간 시작일(계약서)",
    "contract_days": "총 이용일수(계약서)",
    "contract_sessions": "총 이용횟수(계약서)",
    "used_sessions": "이미 이용한 횟수(이용 내역)",
    "termination_requested_at": "해지 요청 일시",
}
REQUIRED_BY_PERIOD = {
    PeriodType.TERM: ["paid_amount", "contract_start", "contract_days", "termination_requested_at"],
    PeriodType.SESSIONS: ["paid_amount", "contract_sessions", "used_sessions", "termination_requested_at"],
    None: ["paid_amount", "termination_requested_at"],  # 기간제/횟수제를 아직 모를 때
}


def period_type_of(case: Case, facts: "UserFacts") -> PeriodType | None:
    """기간제/횟수제. 사용자가 지정하면 그것을, 아니면 계약서 필드(총 일수/총 횟수)로 추론한다. 모호하면 None."""
    if facts.period_type:
        return PeriodType.TERM if facts.period_type == "term" else PeriodType.SESSIONS
    has_days, has_sessions = case.contract_days.value is not None, case.contract_sessions.value is not None
    if has_days and not has_sessions:
        return PeriodType.TERM
    if has_sessions and not has_days:
        return PeriodType.SESSIONS
    return None


def required_fields(period: PeriodType | None) -> dict[str, str]:
    return {n: FIELD_LABELS[n] for n in REQUIRED_BY_PERIOD[period]}


@dataclass
class Deps:
    ocr: OcrEngine
    vlm: VlmAdapter
    workdir: Path
    settings: Settings
    cli: SubscriptionCli | None = None
    keep_raw_ocr: bool = True             # 가상 증빙은 원문 대조 시연에 사용한다


def _ev(node: str, msg: str) -> dict[str, str]:
    return {"node": node, "msg": msg}


# ----------------------------------------------------------------------------- ingest
def ingest(state: GraphState) -> dict:
    """사용자 입력(UserReply)을 상태에 반영한다. 순수 함수(부작용 없음)."""
    inc: UserReply | None = state.get("incoming")
    docs = {d.doc_id: d for d in state.get("docs", [])}
    pending = list(state.get("pending_doc_ids", []))
    raw_pages = list(state.get("raw_pages", []))
    contract_reviews = dict(state.get("contract_reviews", {}))
    masked_pages = list(state.get("masked_pages", []))
    masked_images = list(state.get("masked_images", []))
    raw_items = list(state.get("raw_items", []))
    verified_docs = dict(state.get("verified_docs", {}))
    user_values = dict(state.get("user_values", {}))
    resolutions = dict(state.get("value_resolutions", {}))
    explicit = list(state.get("explicit_fields", []))
    masked_ids = list(state.get("masked_doc_ids", []))
    approvals = dict(state.get("masking_approvals", {}))
    cli_fallbacks = dict(state.get("cli_fallbacks", {}))
    masking = state.get("masking") or MaskingReport()
    manual = list(state.get("manual_masks", []))
    facts = state.get("user_facts") or UserFacts()
    hold = False
    events = []
    log: list[EvidenceLogEntry] = []
    log_base = len(state.get("evidence_log", []))
    if inc is not None:
        added_kinds = {doc.kind for doc in inc.add_docs}
        if added_kinds & SCANNED_KINDS:
            facts = facts.model_copy(update={"reviewed_special_conditions": []})
        # 관련 증빙이 추가되면 이전 사용자 진술을 그대로 우선하지 않고 새 증빙으로 다시 검증한다.
        if "receipt" in added_kinds:
            user_values.pop("paid_amount", None)
            facts = facts.model_copy(update={"confirmed_amount_excluding_deposit": None})
        if "contract" in added_kinds:
            user_values.pop("contract_start", None)
            user_values.pop("contract_end", None)
            facts = facts.model_copy(update={"user_confirmed_present": False, "user_confirmed_absent": False})
        if added_kinds & {"termination_notice", "message_capture", "registered_mail"}:
            user_values.pop("termination_requested_at", None)
            user_values.pop("termination_arrived_at", None)
        for d in inc.add_docs:
            if d.doc_id in docs:  # 같은 doc_id 는 교체: 이전 파생물을 버린다
                raw_pages = [p for p in raw_pages if p.doc_id != d.doc_id]
                contract_reviews.pop(d.doc_id, None)
                masked_pages = [p for p in masked_pages if p.doc_id != d.doc_id]
                masked_images = [m for m in masked_images if not is_masked_image_of(m, d.doc_id)]
                raw_items = [i for i in raw_items if i.doc_id != d.doc_id]
                verified_docs.pop(d.doc_id, None)
                masked_ids = [x for x in masked_ids if x != d.doc_id]
                approvals.pop(d.doc_id, None)  # 문서가 바뀌면 이전 마스킹 확인은 무효
                cli_fallbacks.pop(d.doc_id, None)
                masking = MaskingReport(include_raw=masking.include_raw,
                                        events=[e for e in masking.events if e.doc_id != d.doc_id])
                events.append(_ev("ingest", f"증빙 교체: {d.doc_id}"))
                log.append(make_entry(log_base + len(log) + 1, "replaced", d.doc_id, d.kind, len(d.pages)))
            else:
                events.append(_ev("ingest", f"증빙 추가: {d.doc_id} ({d.kind}, {len(d.pages)}쪽)"))
                log.append(make_entry(log_base + len(log) + 1, "added", d.doc_id, d.kind, len(d.pages)))
            docs[d.doc_id] = d
            if d.doc_id not in pending:
                pending.append(d.doc_id)
        # 수동 마스킹 영역: 바뀐 문서는 마스킹본이 달라지므로 이전 파생물·승인을 버리고 OCR 원문으로 다시 마스킹한다.
        changed = {r.doc_id for r in inc.manual_masks} | set(inc.clear_manual_masks)
        changed &= set(docs)
        if changed:
            manual = [r for r in manual if r.doc_id not in changed] + [r for r in inc.manual_masks if r.doc_id in changed]
            for doc_id in sorted(changed):
                masked_pages = [p for p in masked_pages if p.doc_id != doc_id]
                masked_images = [m for m in masked_images if not is_masked_image_of(m, doc_id)]
                raw_items = [i for i in raw_items if i.doc_id != doc_id]
                verified_docs.pop(doc_id, None)
                masked_ids = [x for x in masked_ids if x != doc_id]
                approvals.pop(doc_id, None)  # 마스킹본이 바뀌므로 이전 마스킹 확인은 무효
                cli_fallbacks.pop(doc_id, None)
                masking = MaskingReport(include_raw=masking.include_raw,
                                        events=[e for e in masking.events if e.doc_id != doc_id])
                if doc_id not in pending:
                    pending.append(doc_id)
            events.append(_ev("ingest", f"수동 마스킹 영역 갱신: {sorted(changed)}"))
        if "paid_amount" in inc.field_values and "confirmed_amount_excluding_deposit" not in inc.facts:
            facts = facts.model_copy(update={"confirmed_amount_excluding_deposit": None})
        if inc.field_values:
            # 사용자가 직접 입력·정정한 값은 명시 선택이다. 이전 해소 기록은 버리고(새 선택이므로) 증빙과 다르면 두 값을 함께 새로 기록한다.
            for name in inc.field_values:
                resolutions.pop(name, None)
                if name not in explicit:
                    explicit.append(name)
            user_values.update(inc.field_values)
            events.append(_ev("ingest", f"사용자 값 입력: {sorted(inc.field_values)}"))
        if inc.facts:
            merged = {**facts.model_dump(), **inc.facts}
            if inc.facts.get("declared_promotions"):   # 목록은 덮어쓰지 않고 더한다(앞 턴에 알린 혜택을 잃지 않게)
                merged["declared_promotions"] = facts.model_dump()["declared_promotions"] + list(inc.facts["declared_promotions"])
            facts = UserFacts.model_validate(merged)
            unique: dict[tuple, Promotion] = {}
            for p in facts.declared_promotions:    # 값까지 같은 진술은 한 번만 둔다
                unique.setdefault((p.type, p.months, p.days, p.sessions, p.percent, p.amount), p)
            if len(unique) != len(facts.declared_promotions):
                facts = facts.model_copy(update={"declared_promotions": list(unique.values())})
            events.append(_ev("ingest", f"사용자 사실 갱신: {sorted(inc.facts)}"))
        hold = inc.hold
        if inc.approve_masking:
            approvals.update(inc.approve_masking)
            events.append(_ev("ingest", f"마스킹 확인 수신: {sorted(inc.approve_masking)}"))
    return {"masked_doc_ids": masked_ids, "masking_approvals": approvals, "masking": masking, "manual_masks": manual, "incoming": None, "docs": list(docs.values()), "pending_doc_ids": pending, "raw_pages": raw_pages,
            "masked_pages": masked_pages, "masked_images": masked_images, "raw_items": raw_items,
            "contract_reviews": contract_reviews, "verified_docs": verified_docs,
            "user_values": user_values, "value_resolutions": resolutions, "explicit_fields": explicit, "user_facts": facts, "hold": hold, "events": events, "evidence_log": log,
            "cli_fallbacks": cli_fallbacks,
            **({"retry_doc_ids": [], "retry_targets": [], "retry_attempted": [], "retry_round": 0, "retry_stalled": False,
                "auto_cli_partial": {}, "auto_cli_engines": {}}
               if inc and inc.add_docs else {})}


# ----------------------------------------------------------------------------- mask
def make_mask(deps: Deps):
    def mask(state: GraphState) -> dict:
        done = set(state.get("masked_doc_ids", []))
        pending = [d for d in state.get("docs", [])
                   if d.doc_id in state.get("pending_doc_ids", []) and d.doc_id not in done]
        if not pending:
            return {}
        old = state.get("masking") or MaskingReport()
        report = MaskingReport(include_raw=old.include_raw, events=list(old.events))
        workdir = deps.workdir / state["case_id"]
        pending_ids = {d.doc_id for d in pending}
        cache = {(p.doc_id, p.page): p for p in state.get("raw_pages", []) if p.doc_id in pending_ids}  # 수동 영역 재마스킹 시 OCR 재사용
        raw, masked, imgs = ocr_and_mask_docs(pending, deps.ocr, workdir, report,
                                              manual=list(state.get("manual_masks", [])), raw_cache=cache)
        contract_reviews = {**state.get("contract_reviews", {}), **{
            doc.doc_id: review_contract_pages([page for page in raw if page.doc_id == doc.doc_id])
            for doc in pending if doc.kind == "contract"
        }}
        return {"raw_pages": [p for p in state.get("raw_pages", []) if p.doc_id not in pending_ids] + raw
                if deps.keep_raw_ocr else [],
                "contract_reviews": contract_reviews,
                "masked_pages": list(state.get("masked_pages", [])) + masked,
                "masked_images": list(state.get("masked_images", [])) + imgs, "masking": report,
                "masked_doc_ids": sorted(done | {d.doc_id for d in pending}),
                "events": [_ev("mask", f"OCR·마스킹 {len(raw)}쪽, 마스킹 {len(report.events) - len(old.events)}건")]}
    return mask


# ----------------------------------------------------------------------------- masking_review (하드 게이트)
def _pending_fingerprints(state: GraphState) -> dict[str, str]:
    return _fingerprints(state, state.get("pending_doc_ids", []))


def _fingerprints(state: GraphState, doc_ids: list[str], images: dict[Path, bytes] | None = None) -> dict[str, str]:
    report = state.get("masking") or MaskingReport()
    fingerprints = {d: masking_fingerprint(d, state.get("masked_pages", []), report) for d in doc_ids}
    if (state.get("extraction") or ExtractionChoice()).mode != "cli_auto":
        return fingerprints
    # 자동 전송용 확인 지문에는 사용자가 본 PNG 내용도 포함한다.
    for doc_id, fingerprint in fingerprints.items():
        paths = sorted(Path(path) for path in state.get("masked_images", []) if is_masked_image_of(path, doc_id))
        digest = hashlib.sha256(fingerprint.encode())
        for path in paths:
            digest.update(path.name.encode())
            digest.update(hashlib.sha256(images[path] if images is not None else path.read_bytes()).digest())
        fingerprints[doc_id] = digest.hexdigest()[:32]
    return fingerprints


def _review_docs(state: GraphState, ids: list[str], expected: dict[str, str]) -> list[dict]:
    kinds = {d.doc_id: d.kind for d in state.get("docs", [])}
    images = {Path(path).name: str(path) for path in state.get("masked_images", [])}
    docs = []
    for doc_id in ids:
        pages = sorted((p for p in state.get("masked_pages", []) if p.doc_id == doc_id), key=lambda p: p.page)
        docs.append({"doc_id": doc_id, "kind": kinds[doc_id], "fingerprint": expected[doc_id],
                     "masked_pages": [{"page": p.page, "text": p.text} for p in pages],
                     "masked_images": [images[f"{doc_id}_p{p.page}.png"] for p in pages]})
    return docs


def make_masking_review(deps: Deps):
    def masking_review(state: GraphState) -> dict:
        """외부 VLM 에 보내기 전, 사용자가 마스킹 결과를 확인해야 한다. 확인 전에는 extract 로 갈 수 없다."""
        expected = _pending_fingerprints(state)
        approvals = state.get("masking_approvals", {})
        unapproved = [d for d, fp in expected.items() if approvals.get(d) != fp]
        if not unapproved:
            return {}
        prompts = state.get("masking_prompts", 0)
        if state.get("hold") or prompts >= deps.settings.max_masking_prompts:
            return {"events": [_ev("masking_review", f"마스킹 미확인 → 외부 전송 보류: {unapproved}")]}
        # interrupt 이전: 순수한 payload 조립만(마스킹된 내용만 보여준다. 원문은 포함하지 않는다)
        docs = _review_docs(state, unapproved, expected)
        report = state.get("masking") or MaskingReport()
        for doc in docs:
            counts: dict[str, int] = {}
            for event in report.events:
                if event.doc_id == doc["doc_id"]:
                    counts[event.kind] = counts.get(event.kind, 0) + 1
            doc["masking_summary"] = counts
        payload = {"kind": "masking_review", "status": "ASKING", "case_id": state["case_id"], "docs": docs,
                   "how_to_reply": "마스킹된 내용을 확인하고 approve_masking={doc_id: fingerprint} 로 승인하세요. "
                                   "승인 전에는 외부로 아무것도 전송되지 않습니다. 가려지지 않은 개인정보가 있으면 승인하지 말고 알려주세요."}
        reply = interrupt(payload)
        return {"incoming": UserReply.model_validate(reply), "masking_prompts": prompts + 1,
                "events": [_ev("masking_review", f"사용자 응답 수신: {unapproved}")]}
    return masking_review


def route_after_masking_review(state: GraphState) -> str:
    if state.get("incoming") is not None:  # 방금 사용자가 응답함 → 반영하고(승인 포함) 다시 확인
        return "ingest"
    expected = _pending_fingerprints(state)
    approvals = state.get("masking_approvals", {})
    ok = all(approvals.get(d) == fp for d, fp in expected.items())
    if not ok or (state.get("hold") and state.get("pending_doc_ids")):
        return "verify_quotes"
    choice = state.get("extraction") or ExtractionChoice()
    return "cli_import" if choice.mode == "cli" and expected else "extract"


# ----------------------------------------------------------------------------- extract
def make_extract(deps: Deps):
    def extract(state: GraphState) -> dict:
        pending_ids = set(state.get("pending_doc_ids", []))
        if not pending_ids:
            return {}
        choice = state.get("extraction") or ExtractionChoice()
        if choice.mode == "ollama":
            return _run_ollama(state, deps.settings, choice)
        if choice.mode == "cli_auto":
            return _run_subscription(state, deps.cli)
        pend_pages = [p for p in state.get("masked_pages", []) if p.doc_id in pending_ids]
        pend_imgs = [m for m in state.get("masked_images", [])
                     if any(Path(m).name.startswith(f"{i}_p") for i in pending_ids)]
        kinds = {d.doc_id: d.kind for d in state["docs"] if d.doc_id in pending_ids}
        # 하드 게이트: 승인된 마스킹 지문과 현재 마스킹본이 모두 일치해야 호출된다(아니면 MaskingNotConfirmed).
        res = GatedVlm(deps.vlm).extract(pend_imgs, masked_text_of(pend_pages), kinds,
                                         approvals=state.get("masking_approvals", {}),
                                         expected=_pending_fingerprints(state))
        return {"raw_items": list(state.get("raw_items", [])) + res.items, "pending_doc_ids": [],
                "events": [_ev("extract", f"VLM({getattr(deps.vlm, 'name', '?')}) 추출 {len(res.items)}건")]}
    return extract


def _store_extraction(state: GraphState, extracted: RawExtraction, expected: dict[str, str], origin: str) -> dict:
    masked = state.get("masked_pages", [])
    kinds = {d.doc_id: d.kind for d in state.get("docs", [])}
    source_kinds = {
        "paid_amount": "receipt", "contract_refund_text": "contract", "vendor_refund_amount": "seller_reply",
        "vendor_formula_text": "seller_reply", "vendor_deduction_item": "seller_reply", "seller_deductions": "seller_reply",
    }
    accepted = [
        item for item in extracted.items
        if item.doc_id in expected and kinds[item.doc_id] == source_kinds.get(item.field, kinds[item.doc_id])
        and locate_quote(item.quote, masked, item.doc_id, item.page) is not None
    ]
    # 인용문이 원문에 없어 여기서 제외된 값도 '그 증빙이 주장한 값'으로 남겨, 확정된 다른 값과 다르면 충돌로 보이게 한다.
    # (영수증 한 장의 인용이 OCR 오독으로 어긋났다고 다른 영수증 값만 조용히 확정하지 않으려는 것. 문서 종류가 허용하지 않는 필드는 제외)
    checked = dict(state.get("verified_docs", {}))
    for item in extracted.items:
        if (item.doc_id in expected and kinds[item.doc_id] == source_kinds.get(item.field, kinds[item.doc_id])
                and check_doc_kind(item.field, kinds[item.doc_id]) is None
                and locate_quote(item.quote, masked, item.doc_id, item.page) is None):
            document = checked.get(item.doc_id) or VerifiedDocument()
            checked[item.doc_id] = document.model_copy(update={"dropped": document.dropped + [(item.field, item.value)]})
    return {"raw_items": state.get("raw_items", []) + accepted, "pending_doc_ids": [], "extraction_error": "",
            "verified_docs": checked, "auto_cli_partial": {},
            "retry_doc_ids": list(expected),
            "events": [_ev("extract", f"{origin} 문서 인용 확인 {len(accepted)}건, 제외 {len(extracted.items) - len(accepted)}건")]}


def _run_ollama(state: GraphState, settings: Settings, choice: ExtractionChoice) -> dict:
    expected = _pending_fingerprints(state)
    require_masking(expected, state.get("masking_approvals"), expected)
    docs = _review_docs(state, list(expected), expected)
    items = []
    try:
        adapter = OllamaVlm(settings.ollama_vlm_url, choice.model)
        for doc in docs:
            for page, image in zip(doc["masked_pages"], doc["masked_images"], strict=True):
                extracted = adapter.read_page(doc_id=doc["doc_id"], kind=doc["kind"], page=page["page"],
                                              image=Path(image), ocr=page["text"])
                items.extend(extracted.items)
    except OllamaUnavailable as exc:
        return {"extraction_error": str(exc), "events": [_ev("extract", "로컬 추출 보류")]}
    except ValueError:
        return {"extraction_error": "로컬 Ollama 주소 설정을 확인하세요.", "events": [_ev("extract", "로컬 주소 오류")]}
    return _store_extraction(state, RawExtraction(items=items), expected, f"Ollama {choice.model}")


def _auto_error(message: str, *, partial: dict | None = None) -> dict:
    return {"extraction_error": message, "auto_cli_partial": partial or {},
            "events": [_ev("extract", "구독 CLI 자동 추출 보류")]}


CLI_EXTRACTION_ERRORS = {
    "subscription_required": "구독 로그인 확인 필요",
    "model_unavailable": "모델 사용 불가",
    "missing": "CLI 설치 확인 필요",
    "unavailable": "연결 확인 필요",
    "timeout": "시간 초과",
    "busy": "다른 요청 처리 중",
    "quota": "구독 한도 확인 필요",
    "invalid_response": "응답 형식 확인 필요",
    "image_limit": "승인 이미지 수 또는 크기 초과",
}


def _run_subscription(state: GraphState, cli: SubscriptionCli | None) -> dict:
    if cli is None:
        return _auto_error("구독 CLI 자동 호출 설정을 확인해 주세요.")
    ids = state["pending_doc_ids"]
    try:
        images = {Path(path): Path(path).read_bytes() for path in state.get("masked_images", [])
                  if any(is_masked_image_of(path, doc_id) for doc_id in ids)}
        expected = _fingerprints(state, ids, images)
        approvals = state.get("masking_approvals", {})
        require_masking(ids, approvals, expected)
        docs = _review_docs(state, ids, expected)
        paths, pages = [], []
        for doc in docs:
            for page, path in zip(doc["masked_pages"], doc["masked_images"], strict=True):
                path = Path(path)
                paths.append(path)
                pages.append(PageText(doc["doc_id"], doc["kind"], page["page"], path.name, page["text"]))
        kinds = {doc["doc_id"]: doc["kind"] for doc in docs}
    except (OSError, KeyError, MaskingNotConfirmed):
        return _auto_error("마스킹본이 바뀌었거나 사라졌습니다. 표시된 증빙을 다시 확인해 주세요.")

    def read(route: Route, *, review: bool = False) -> RawExtraction:
        adapter = ApprovedCliVlm(cli, route, images)
        return GatedVlm(adapter).extract(paths, build_request(pages, review=review), kinds,
                                        approvals=approvals, expected=expected)

    partial = state.get("auto_cli_partial", {})
    errors = []
    if partial.get("fingerprints") == expected:
        primary = Route(partial["provider"], partial["model"])
        first = RawExtraction.model_validate(partial["output"])
    else:
        for primary in cli.available("extract"):
            try:
                first = read(primary)
                break
            except CliFailure as failure:
                reason = CLI_EXTRACTION_ERRORS.get(failure.code, "호출 실패")
                errors.append(f"{primary.provider} · {reason}")
        else:
            reason = ", ".join(errors) if errors else "연결 또는 역할 모델 확인 필요"
            return _auto_error(f"구독 CLI 1차 추출을 완료하지 못했습니다. {reason}")
    primary_label = cli_model_label(primary.provider, primary.model)
    default_review = cli.configured("review")
    needs_review = primary.provider == "claude" and cli.status("codex") == "connected" and bool(default_review)
    if needs_review:
        previous = {"fingerprints": expected, "provider": primary.provider, "model": primary.model,
                    "output": first.model_dump(mode="json")}
        try:
            second = read(default_review[0], review=True)
        except CliFailure as failure:
            reason = CLI_EXTRACTION_ERRORS.get(failure.code, "호출 실패")
            return _auto_error(f"1차 추출은 보관했습니다. Codex 교차 검토를 완료하지 못했습니다. {reason}",
                               partial=previous)
        review_label = cli_model_label(default_review[0].provider, default_review[0].model)
        return {**_store_extraction(state, _merge_cli(first, second), expected,
                                    f"자동 1차 추출 · {primary_label} / 교차 검토 · {review_label}"),
                "extraction": _used_choice(state, primary, review_label),
                "auto_cli_engines": {"증빙 추출 에이전트": primary_label, "증빙 교차 검토 에이전트": review_label}}
    fallbacks = {**state.get("cli_fallbacks", {}), **dict.fromkeys(expected, primary_label)}
    return {**_store_extraction(state, first, expected, f"자동 단일 CLI · {primary_label}"), "cli_fallbacks": fallbacks,
            "extraction": _used_choice(state, primary, ""),
            "auto_cli_engines": {"증빙 추출 에이전트": primary_label,
                                 "증빙 교차 검토 에이전트": "단일 CLI · 교차 검토 생략"}}


def _used_choice(state: GraphState, primary: Route, reviewed_by: str) -> ExtractionChoice:
    """자동 추출에서 실제로 읽은 CLI·모델을 기록한다(쓰지 않은 로컬 VLM 기본값은 비운다). 값 추출·계산과 무관."""
    choice = state.get("extraction") or ExtractionChoice(mode="cli_auto")
    return choice.model_copy(update={"cli": primary.provider, "cli_model": primary.model, "model": None,
                                     "reviewed_by": reviewed_by})


def _merge_cli(first: RawExtraction, second: RawExtraction) -> RawExtraction:
    items = {}
    for item in [*first.items, *second.items]:
        key = (item.field, item.value, item.doc_id, item.page, item.quote)
        items.setdefault(key, item)
    return RawExtraction(items=list(items.values()))


def cli_import(state: GraphState) -> dict:
    expected = _pending_fingerprints(state)
    require_masking(expected, state.get("masking_approvals"), expected)
    payload = {"kind": "cli_import", "docs": _review_docs(state, list(expected), expected)}
    reply = UserReply.model_validate(interrupt(payload))
    if reply.hold:
        return {"hold": True}
    if reply.approve_masking != expected:
        raise ValueError("현재 승인된 문서 묶음의 CLI 결과가 필요합니다.")
    choice = state["extraction"]
    primary = cli_model_label(choice.cli, choice.cli_model)
    if choice.review_cli is None:
        if reply.cli_extraction is None or reply.cli_review is not None or reply.allow_single_cli:
            raise ValueError("1차 추출 역할의 결과를 제출해 주세요.")
        return _store_extraction(state, reply.cli_extraction, expected, f"1차 추출 · {primary}")
    reviewer = cli_model_label(choice.review_cli, choice.review_cli_model)
    if reply.allow_single_cli:
        result = reply.cli_extraction or reply.cli_review
        if result is None or (reply.cli_extraction is not None and reply.cli_review is not None):
            raise ValueError("단일 처리로 계속할 CLI 결과 하나를 제출해 주세요.")
        source = primary if reply.cli_extraction is not None else reviewer
        fallbacks = {**state.get("cli_fallbacks", {}), **dict.fromkeys(expected, source)}
        return {**_store_extraction(state, result, expected, f"교차 검토 생략 · 사용자 선택 · {source}"),
                "cli_fallbacks": fallbacks}
    if reply.cli_extraction is None or reply.cli_review is None:
        raise ValueError("선택한 추출·교차 검토 역할의 결과를 제출해 주세요.")
    return _store_extraction(state, _merge_cli(reply.cli_extraction, reply.cli_review), expected,
                             f"1차 추출 · {primary} / 교차 검토 · {reviewer}")


def extraction_recovery(state: GraphState) -> dict:
    reply = UserReply.model_validate(interrupt({"kind": "extraction_error", "message": state["extraction_error"]}))
    if reply.use_manual_cli and state["extraction"].mode == "cli_auto":
        return {"hold": False, "extraction_error": "", "extraction": ExtractionChoice(mode="cli"),
                "auto_cli_partial": {}, "auto_cli_engines": {}, "masking_approvals": {}, "masking_prompts": 0}
    return {"hold": reply.hold, "extraction_error": ""}


def route_after_extraction_recovery(state: GraphState) -> str:
    if state.get("hold"):
        return "verify_quotes"
    return "masking_review" if state["extraction"].mode in {"cli", "cli_auto"} else "extract"


# ----------------------------------------------------------------------------- verify_quotes
def _promotions_for(state: GraphState, docs) -> list[Promotion]:
    """가입 프로모션 = 마스킹된 쪽에서 감지한 후보 + 사용자가 직접 알려 준 혜택.
    마스킹본에서 감지하므로 원문 개인정보가 라벨에 섞이지 않고, 추가 OCR 도 하지 않는다.
    사용자가 알려 준 혜택은 증빙이 아니므로 항상 USER_STATED 로만 둔다(확정치와 구분)."""
    found = detect_promotions(state.get("masked_pages", []), {d.doc_id: d.kind for d in docs})
    facts = state.get("user_facts") or UserFacts()
    def same(a: Promotion, b: Promotion) -> bool:
        return a.type is b.type and all(getattr(a, k) == getattr(b, k)
                                        for k in ("months", "days", "sessions", "percent", "amount"))
    # 문서에서 이미 확인된 것과 값까지 같은 사용자 진술은 같은 혜택의 중복이라 더하지 않는다(금액·개월 이중 합산 방지)
    declared = [p.model_copy(update={"status": FieldStatus.USER_STATED, "updated_by": "user"})
                for p in facts.declared_promotions if not any(same(p, f) for f in found)]
    return found + declared


def make_verify_quotes(deps: Deps):
    def verify_quotes(state: GraphState) -> dict:
        docs = state.get("docs", [])
        items = state.get("raw_items", [])
        user_values = state.get("user_values", {})
        resolutions = state.get("value_resolutions", {})
        report: dict = {}
        update = {}
        if deps.keep_raw_ocr:
            case, rejected = build_case(state["case_id"], docs, items, state.get("raw_pages", []), user_values, resolutions, report, set(state.get("explicit_fields", [])))
        else:
            checked = dict(state.get("verified_docs", {}))
            by_doc = {}
            for item in items:
                by_doc.setdefault(item.doc_id, []).append(item)
            for doc in docs:
                candidates = by_doc.get(doc.doc_id, [])
                if not candidates:
                    continue
                page_numbers = sorted({item.page for item in candidates if 1 <= item.page <= len(doc.pages)})
                # 원본 OCR은 이 노드 안에서만 사용한다. 이미 검증한 문서는 확인된 값과 인용으로 재사용한다.
                pages = [deps.ocr.read(doc.pages[n - 1], doc.doc_id, n) for n in page_numbers]
                result = verify_items({doc.doc_id: doc.kind}, candidates, pages)
                if previous := checked.get(doc.doc_id):
                    result.items = previous.items + result.items
                    result.deductions = previous.deductions + result.deductions
                    result.rejected = previous.rejected + result.rejected
                    result.dropped = previous.dropped + result.dropped
                checked[doc.doc_id] = result
            case, rejected = build_verified_case(state["case_id"], docs, list(checked.values()), user_values, resolutions, report, set(state.get("explicit_fields", [])))
            update = {"verified_docs": checked, "raw_items": []}
        update["value_conflicts"] = report.get("conflicts", [])
        update["value_resolutions"] = report.get("resolutions", {})   # 지금도 유효한 기록만 남는다(증빙·진술이 바뀐 항목은 무효)
        # 직접 입력은 일회성이다: 이번 검증에서 반영·기록으로 소비됐으므로 표시를 지운다. 남겨 두면 증빙이 바뀌어 기록이 무효가 된 뒤
        # 같은 진술이 사용자의 재확인 없이 다시 적용된다(이후 재분석은 해소 기록으로 같은 결과를 낸다).
        if state.get("explicit_fields"):
            update["explicit_fields"] = []
        case.promotions = _promotions_for(state, docs)
        return {"case": case, "rejected": rejected, **update,
                "events": [_ev("verify_quotes", f"quote 검증: 거부 {len(rejected)}건 {sorted({r for _, r in rejected})}")]}
    return verify_quotes


# ----------------------------------------------------------------------------- reconcile
def reconcile(state: GraphState) -> dict:
    """충돌·누락 탐지. 값은 확정하지 않고 Issue 로 남긴다."""
    case: Case = state["case"].model_copy(deep=True)
    facts = state.get("user_facts") or UserFacts()
    issues: list[Issue] = []
    paid, disc = case.paid_amount, case.discounted_price
    receipt_pages = _receipt_pages(state)
    ambiguities = payment_ambiguities(receipt_pages)
    if ambiguities and paid.status is not FieldStatus.USER_STATED:
        if paid.status is FieldStatus.CONFIRMED:
            case.paid_amount = Field(value=None, status=FieldStatus.CONFLICT, evidence=paid.evidence)
        issues.append(Issue(
            field="paid_amount", kind="confirm_payment_transactions", blocking=True,
            message=f"영수증에 {', '.join(ambiguities)}이(가) 보입니다. 같은 회원권의 실제 결제액을 확인해 주세요.",
            candidates=_field_candidates("paid_amount", paid),
            unblock=("회원권에 해당하는 승인·취소 내역과 영수증을 확인해 주세요. 할부 회차를 별도 결제로 합치지 마세요. "
                     "직접 입력한 금액은 가정으로 표시됩니다.")))

    if paid.status is FieldStatus.CONFIRMED and disc.value is not None and paid.value != disc.value:
        cands = [{"source": "영수증 결제액", "value": str(paid.value)},
                 {"source": "계약서 할인가", "value": str(disc.value)}]
        case.paid_amount = Field(value=None, status=FieldStatus.CONFLICT, evidence=paid.evidence + disc.evidence)
        issues.append(Issue(field="paid_amount", kind="conflict", candidates=cands,
                            message=f"계약서 할인가({disc.value}원)와 영수증 결제액({paid.value}원)이 달라 금액을 확정하지 않았습니다.",
                            unblock="결제 금액을 하나로 확인(증빙 추가 또는 값 수정)하면 다시 계산할 수 있습니다."))
    start, end, days = case.contract_start, case.contract_end, case.contract_days
    # 사용자가 종료일을 별도로 확인한 뒤에도 계약서의 기존 총 일수가 맞지 않으면 일수를 다시 묻는다.
    # 서로 다른 기간 기준을 혼합한 채 검산하지 않는다. 종료일로 총 일수를 자동 확정하지도 않는다.
    if (end.status is FieldStatus.USER_STATED and start.value is not None and days.value is not None
            and not any(p.type is PromotionType.SERVICE_PERIOD for p in case.promotions)
            and abs((end.value - start.value).days + 1 - int(days.value)) > 1):
        case.contract_days = Field(value=None, status=FieldStatus.CONFLICT, evidence=days.evidence)
    if (all(f.status is FieldStatus.CONFIRMED for f in (start, end, days))
            and not any(p.type is PromotionType.SERVICE_PERIOD for p in case.promotions)):
        span = (end.value - start.value).days + 1   # 양 끝 포함으로 센 일수. 시작·종료일 산입 차이는 1일까지 허용한다.
        if abs(span - int(days.value)) > 1:
            cands = [{"source": "계약서 종료일", "value": end.value.isoformat()},
                     {"source": "총 이용일수로 계산한 종료일",
                      "value": (start.value + timedelta(days=int(days.value) - 1)).isoformat()}]
            case.contract_end = Field(value=None, status=FieldStatus.CONFLICT, evidence=end.evidence + days.evidence)
            issues.append(Issue(field="contract_end", kind="conflict", candidates=cands,
                                message=f"계약서 종료일({end.value})과 총 이용일수({days.value}일)가 서로 맞지 않아 종료일을 확정하지 않았습니다.",
                                unblock="계약 종료일을 하나로 확인(증빙 추가 또는 값 입력)하면 다시 계산할 수 있습니다."))
    if state.get("pending_doc_ids"):
        approved = all(state.get("masking_approvals", {}).get(doc_id) == fp
                       for doc_id, fp in _pending_fingerprints(state).items())
        if approved:
            issues.append(Issue(field="extraction", kind="extraction_incomplete",
                                message="승인한 증빙의 추출을 완료하지 못해 검산을 보류했습니다.",
                                unblock="선택한 방식으로 남은 문서의 추출을 완료하면 다시 계산할 수 있습니다."))
        else:
            issues.append(Issue(field="masking", kind="masking_unconfirmed",
                                message=f"마스킹 확인 전이라 외부 추출을 하지 않은 문서가 있습니다: {sorted(state['pending_doc_ids'])}",
                                unblock="마스킹 결과를 확인(승인)하면 추출을 진행해 다시 계산할 수 있습니다."))
    period = period_type_of(case, facts)
    start_issue = _start_date_question(case, period)
    if start_issue is None and (not ambiguities or paid.status is FieldStatus.USER_STATED):
        start_issue = _late_payment_question(receipt_pages, case, period)
    if start_issue is not None:
        issues.append(start_issue)
        case.contract_start = Field(value=None, status=FieldStatus.CONFLICT,
                                    evidence=case.contract_start.evidence + case.first_visit.evidence)
    if period is None:
        both = case.contract_days.value is not None and case.contract_sessions.value is not None
        conflicting = [FIELD_LABELS[name] for name in ("contract_days", "contract_sessions")
                       if getattr(case, name).status is FieldStatus.CONFLICT]
        message = "총 이용일수(기간제) 또는 총 이용횟수(횟수제)를 확인할 증빙이 없습니다."
        if conflicting:
            message = f"{', '.join(conflicting)}의 값이 충돌합니다. 계약 유형과 계약서의 값을 확인해 주세요."
        elif both:
            message = "계약서에 총 이용일수와 총 이용횟수가 모두 있습니다. 기간제인지 횟수제인지 확인해 주세요."
        issues.append(Issue(
            field="period_type", kind="choose_period_type",
            message=message,
            unblock="기간제/횟수제와 총 이용일수(또는 총 이용횟수)를 확인하면 다시 계산할 수 있습니다."))
    for name, label in required_fields(period).items():
        if any(i.field == name for i in issues):
            continue
        f = getattr(case, name)
        if f.status is FieldStatus.MISSING:
            cands = []
            msg = f"{label}을(를) 확인할 증빙이 없습니다."
            if name == "paid_amount" and disc.value is not None:
                cands = [{"source": "계약서 할인가(참고, 결제 증빙 아님)", "value": str(disc.value)}]
                msg = f"영수증 등 결제 증빙이 없어 결제액을 확정할 수 없습니다(계약서 할인가 {disc.value}원은 참고값)."
            issues.append(Issue(field=name, kind="missing", message=msg, candidates=cands,
                                unblock=f"{label}을(를) 확인할 증빙을 추가하거나 값을 입력하면 다시 계산할 수 있습니다."))
        elif f.status is FieldStatus.CONFLICT:
            opened = next((c for c in state.get("value_conflicts", []) if c["field"] == name), None)
            message = f"{label}의 값이 증빙(quote)과 일치하지 않거나 서로 다른 값이 있어 확정하지 않았습니다."
            if opened:
                message = (f"{label}이(가) 증빙에서는 {', '.join(opened['evidence'])}인데 알려 주신 값은 {opened['user']}로 서로 달라 확정하지 않았습니다. "
                           f"증빙 값이 맞으면 그 값을, 알려 주신 값이 맞으면 {opened['user']}을(를) 다시 입력해 주세요(이 경우 증빙과 다른 값으로 가정해 계산하고 그렇게 표시합니다).")
            issues.append(Issue(field=name, kind="conflict",
                                candidates=_field_candidates(name, f),
                                message=message,
                                unblock=f"{label}을(를) 하나로 확인하면 다시 계산할 수 있습니다."))
    # 해지 도달 증빙: 계산을 막지는 않지만(요청일 기준으로 진행 가능) 사용자가 선택할 수 있게 묻는다.
    arrived = case.termination_arrived_at
    if arrived.status is FieldStatus.CONFLICT:
        issues.append(Issue(field="termination_arrived_at", kind="conflict", blocking=False,
                            message="해지 도달 시각이 문서마다 달라 확정하지 않았습니다.",
                            unblock="도달 시각이 하나로 확인되면 도달일 기준 금액을 표시할 수 있습니다."))
    elif arrived.status is FieldStatus.MISSING and facts.arrival_choice != "skip":
        issues.append(Issue(
            field="termination_arrived_at", kind="choose_arrival", blocking=False,
            message="해지 도달 증빙이 없습니다. 증빙을 추가하거나, 도달 시각을 직접 입력하거나, 요청일 기준으로만 진행하도록 선택하세요.",
            candidates=[{"source": g.value, "value": desc} for g, desc in ARRIVAL_CHOICES.items()],
            unblock="도달 증빙을 추가하면 도달일 기준 금액과 기한을 함께 표시할 수 있습니다."))
    # 서비스 기간 후보('12+3' 등 단위 없는 표기): 개월·일 단위를 확인하지 못해 확정하지 않았다. 계산을 막지 않고 한 번만 묻는다.
    candidates = [p for p in case.promotions
                  if p.type is PromotionType.SERVICE_PERIOD and p.status is FieldStatus.MISSING]
    resolved = bool(facts.declared_promotions) or any(   # 사용자가 혜택을 알려 줬다면 같은 질문을 되풀이하지 않는다
        p.type is PromotionType.SERVICE_PERIOD and p.status is not FieldStatus.MISSING for p in case.promotions)
    if candidates and not resolved and facts.promotion_choice != "skip":
        issues.append(Issue(
            field="promotions", kind="choose_promotion", blocking=False,
            message=("서비스 기간으로 보이는 표기가 있으나 단위(개월·일)를 확인할 수 없어 확정하지 않았습니다. "
                     "서비스 기간이 맞다면 몇 개월(또는 며칠)인지 알려 주세요. 해당 없으면 건너뛸 수 있습니다."),
            candidates=[{"source": "문서 표기", "value": p.label} for p in candidates],
            unblock="서비스 기간을 확인하면 기간 해석별 금액을 함께 표시할 수 있습니다."))
    # 서비스 기간 개월 수가 확인됐고 기간제 계약일 때: 계약서의 총 이용일수가 서비스 기간을 포함하는지는 문서의 사실이다.
    known_service = [p for p in case.promotions if p.type is PromotionType.SERVICE_PERIOD and p.months
                     and p.status in (FieldStatus.CONFIRMED, FieldStatus.USER_STATED)]
    if (known_service and period is not PeriodType.SESSIONS and case.contract_days.value is not None
            and facts.contract_days_includes_service is None and facts.promotion_choice != "skip"):
        issues.append(Issue(
            field="promotions", kind="choose_service_basis", blocking=False,
            message=(f"계약서의 총 이용일수({case.contract_days.value}일)에 서비스 기간 {sum(p.months for p in known_service)}개월이 "
                     "포함돼 있는지 계약서에서 확인해 알려 주세요. 모르면 건너뛸 수 있습니다."),
            candidates=[{"source": "포함", "value": "contract_days_includes_service=true"},
                        {"source": "포함하지 않음", "value": "contract_days_includes_service=false"}],
            unblock="포함 여부를 확인하면 서비스 기간 해석별 금액을 함께 표시할 수 있습니다."))
    issues.extend(_special_condition_questions(state, facts))
    return {"case": case, "issues": issues,
            "events": [_ev("reconcile", f"이슈 {len(issues)}건: {[(i.field, i.kind) for i in issues]}")]}


def _field_candidates(name: str, field: Field) -> list[dict[str, str]]:
    """이미 원문 검증된 각각의 인용에서 사용자 선택 후보를 다시 파싱한다."""
    parser = PARSERS.get(name)
    if parser is None:
        return []
    candidates = []
    for evidence in field.evidence:
        value = parser(evidence.quote)
        if value is None:
            continue
        normalized = value.isoformat() if hasattr(value, "isoformat") else str(value)
        candidate = {"source": f"{evidence.doc_id} {evidence.page}쪽", "value": normalized}
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _start_date_question(case: Case, period: PeriodType | None) -> Issue | None:
    """기간제인데 최초 방문일이 계약서의 이용 시작일보다 앞서면, 어느 날짜를 이용 시작일로 볼지 사용자에게 묻는다(차단).
    기간제 계산은 이용 시작일만 쓰므로 방문일이 더 이르다는 사실을 조용히 넘기면 안 된다. 어느 날짜가 맞는지는 판단하지 않는다:
    앞선 방문이 이 회원권의 이용이었는지(예: 체험 방문) 문서로는 알 수 없다. 두 날짜가 모두 증빙으로 확정된 경우에만 묻고,
    사용자가 이미 시작일을 알려 줬으면(USER_STATED) 되풀이하지 않는다. 횟수제는 first_visit 이 이용개시일로 쓰여 대상이 아니다."""
    start, visit = case.contract_start, case.first_visit
    if (period is not PeriodType.TERM or start.status is not FieldStatus.CONFIRMED
            or visit.status is not FieldStatus.CONFIRMED or visit.value >= start.value):
        return None
    return Issue(
        field="contract_start", kind="choose_start_date",
        message=(f"최초 방문일({visit.value})이 계약서의 이용 시작일({start.value})보다 앞섭니다. 앞선 방문이 이 회원권의 실제 이용이었는지 "
                 "(예: 체험 방문이었는지) 문서만으로는 알 수 없어 이용 시작일을 확정하지 않았습니다. 어느 날짜를 이용 시작일로 볼지 알려 주세요."),
        candidates=[{"source": "계약서 이용 시작일", "value": start.value.isoformat()},
                    {"source": "최초 방문일(출석 자료)", "value": visit.value.isoformat()}],
        unblock="이용 시작일을 하나로 알려 주시면 다시 계산합니다. 직접 알려 주신 값은 증빙이 아니라 '가정한 입력'으로 표시됩니다.")


def _receipt_pages(state: GraphState) -> list[tuple[int, str]]:
    receipt_ids = {doc.doc_id for doc in state.get("docs", []) if doc.kind == "receipt"}
    # 두 로컬 OCR 엔진의 승인된 마스킹 텍스트를 확인한다. 서로 다른 날짜면 결제액을 재확인한다.
    return [(page.page, page.text) for primary in state.get("masked_pages", []) if primary.doc_id in receipt_ids
            for page in (primary, *primary.alt_pages)]


def _late_payment_question(pages: list[tuple[int, str]], case: Case, period: PeriodType | None) -> Issue | None:
    """기간제인데 가려진 영수증의 결제일이 계약서의 이용 시작일보다 늦으면, 어느 날짜를 이용 시작일로 볼지 묻는다(차단, 방문일 질문과 같은 답변 경로).
    늦은 결제는 후불·재결제·승인 지연으로 정상일 수 있어 오류라고 단정하지 않고, 결제일로 시작일을 자동 변경하지 않는다.
    영수증 줄에서 서로 다른 결제 날짜가 둘 이상 읽히면(분할·재결제) 어느 것이 최초인지 코드로 알 수 없어 묻지 않는다.
    TODO: 실제 영수증 표본에서 결제일 줄 표기와 오탐 빈도를 측정한다(지금은 합성 표본·단위 테스트 기준)."""
    start = case.contract_start
    if period is not PeriodType.TERM or start.status is not FieldStatus.CONFIRMED:
        return None
    dates = find_payment_dates(pages)
    if len(dates) != 1 or (paid_on := next(iter(dates))) <= start.value:
        return None
    candidates = [{"source": "계약서 이용 시작일", "value": start.value.isoformat()},
                  {"source": "영수증 결제일", "value": paid_on.isoformat()}]
    if case.first_visit.status is FieldStatus.CONFIRMED and case.first_visit.value not in (start.value, paid_on):
        candidates.append({"source": "최초 방문일(출석 자료)", "value": case.first_visit.value.isoformat()})
    return Issue(
        field="contract_start", kind="choose_start_date",
        message=(f"영수증의 결제일({paid_on})이 계약서의 이용 시작일({start.value})보다 늦습니다. 후불 결제나 재결제, 승인 지연일 수 있어 "
                 "문서만으로는 어느 날짜가 맞는지 알 수 없어 이용 시작일을 확정하지 않았습니다. 어느 날짜를 이용 시작일로 볼지 알려 주세요."),
        candidates=candidates,
        unblock="이용 시작일을 하나로 알려 주시면 다시 계산합니다. 직접 알려 주신 값은 증빙이 아니라 '가정한 입력'으로 표시됩니다.")


# 후보 문구가 있을 때 사용자에게 묻는 문장. 계약서가 말하는 것이 아니라 사용자가 실제로 겪은 일을 묻는다
# (부정문 "양도 불가" 같은 오탐도 질문이 '실제 경험'이라 그대로 안전하다).
_SPECIAL_CONDITION_QUESTIONS = {
    "receipt_includes_deposit": "결제 금액에 보증금이 포함돼 있나요?",
    "membership_paused": "실제로 일시정지(휴회)한 적이 있나요?",
    "membership_transferred": "회원권을 양도했거나 양수받은 적이 있나요?",
    "prior_refund_received": "이미 일부를 환급받은 적이 있나요?",
    "bundled_with_other_service": "다른 상품·서비스와 묶어서 결제했나요?",
}


def _special_condition_questions(state: GraphState, facts: UserFacts) -> list[Issue]:
    """마스킹된 쪽에서 찾은 예외 계약 조건 후보를 비차단 질문으로 만든다. 조건을 스스로 켜거나 계산을 보류하지 않는다.
    사용자가 이미 해당한다고 알린 조건은 다시 묻지 않는다(체크는 '문서 선택 저장'의 set_options 경로)."""
    kind_of = {d.doc_id: d.kind for d in state.get("docs", [])}
    pages = [(p.page, p.text) for p in state.get("masked_pages", []) if kind_of.get(p.doc_id) in SCANNED_KINDS]
    out: list[Issue] = []
    for candidate in find_special_condition_candidates(pages):
        if (getattr(facts, candidate.condition) or candidate.condition in facts.reviewed_special_conditions
                or any(i.field == candidate.condition for i in out)):
            continue
        out.append(Issue(
            field=candidate.condition, kind="ask_special_condition", blocking=False,
            message=(f"{candidate.page}쪽에 '{candidate.quote.strip()[:80]}' 문구가 있습니다. "
                     f"{_SPECIAL_CONDITION_QUESTIONS[candidate.condition]}"),
            candidates=[{"source": f"{candidate.page}쪽 문구", "value": candidate.quote.strip()[:80]}],
            unblock="해당함을 확인하면 금액 대신 필요한 확인 내용을 안내합니다. 해당하지 않으면 계속 진행할 수 있습니다."))
    return out


def _retry_plan(state: GraphState) -> list[RepairTarget]:
    case = state["case"]
    kinds = {doc.doc_id: doc.kind for doc in state.get("docs", [])}
    expected = _fingerprints(state, list(kinds))
    approved = state.get("masking_approvals", {})
    pages = [(kinds[p.doc_id], p) for p in state.get("masked_pages", [])
             if p.doc_id in kinds and approved.get(p.doc_id) == expected[p.doc_id]]
    batch = set(state.get("retry_doc_ids", []))
    attempted = {target.key for target in state.get("retry_attempted", [])}
    fields = {}
    for issue in state.get("issues", []):
        if issue.field == "period_type" and not case.contract_days.value and not case.contract_sessions.value:
            fields.update(contract_days="missing", contract_sessions="missing")
        elif issue.kind in {"missing", "conflict", "choose_arrival"} and hasattr(case, issue.field):
            field = getattr(case, issue.field)
            if field.value is None and not field.evidence:  # 근거가 있는 실제 값 충돌은 사람에게 전달
                fields[issue.field] = "quote_unverified" if issue.kind == "conflict" else "missing"
    targets = []
    for field, reason in fields.items():
        target = find_target(field, reason, pages)
        if target and target.doc_id in batch and target.key not in attempted:
            targets.append(target)
    return targets[:MAX_TARGETS_PER_ROUND]


def review_extraction(state: GraphState) -> dict:
    """검증에서 확인된 문제만 인수인계하고, 진행이 없으면 루프를 종료한다."""
    choice = state.get("extraction") or ExtractionChoice()
    if choice.mode != "ollama":
        return {"retry_targets": []}
    round_no = state.get("retry_round", 0)
    last_targets = state.get("retry_targets", [])
    reports = [ExtractionHandoff(sender="verification", receiver="supervisor", round=round_no, target=target,
                                 status=("verified" if getattr(state["case"], target.field).status
                                         is FieldStatus.CONFIRMED else "needs_confirmation"))
               for target in last_targets]
    stalled = (state.get("retry_stalled", False) or
               (bool(reports) and not any(report.status == "verified" for report in reports)))
    targets = []
    if not (stalled or state.get("hold") or state.get("pending_doc_ids")) and round_no < MAX_ROUNDS:
        targets = _retry_plan(state)
    requests = [ExtractionHandoff(sender="verification", receiver="extraction", status="requested",
                                  round=round_no + 1, target=target) for target in targets]
    return {"retry_targets": targets, "retry_stalled": stalled,
            "extraction_handoffs": state.get("extraction_handoffs", []) + reports + requests}


def make_region_retry(deps: Deps):
    def retry_region(state: GraphState) -> dict:
        targets = state["retry_targets"]
        round_no = state.get("retry_round", 0) + 1
        choice = state["extraction"]
        doc_ids = list(dict.fromkeys(target.doc_id for target in targets))
        expected = _fingerprints(state, doc_ids)
        require_masking(doc_ids, state.get("masking_approvals"), expected)
        images = {Path(path).name: Path(path) for path in state["masked_images"]}
        pages = {(page.doc_id, page.page): page for page in state["masked_pages"]}
        raw_pages = {(page.doc_id, page.page): page for page in state.get("raw_pages", [])}
        docs = {doc.doc_id: doc for doc in state["docs"]}
        adapter = OllamaVlm(deps.settings.ollama_vlm_url, choice.model)
        accepted, reports = [], []
        for target in targets:
            page = pages[target.doc_id, target.page]
            doc = docs[target.doc_id]
            raw = raw_pages.get((target.doc_id, target.page))
            if raw is None:
                raw = deps.ocr.read(doc.pages[target.page - 1], target.doc_id, target.page)
            scoped = page.model_copy(update={"words": [word for word in page.words if word.line == target.line]})
            image = images[f"{target.doc_id}_p{target.page}.png"]
            try:
                response = adapter.read_region(doc_id=target.doc_id, kind=doc.kind, page=target.page,
                                               image=image, bbox=target.bbox, ocr=scoped.text, field=target.field)
                items = []
                for item in response.items:
                    if item.field != target.field or (item.doc_id, item.page) != (target.doc_id, target.page):
                        continue
                    crop_quote = locate_quote(item.quote, [scoped], target.doc_id, target.page)
                    original_quote = locate_quote(item.quote, [raw], target.doc_id, target.page)
                    # 같은 숫자가 문서의 다른 곳에 먼저 나오면 그 좌표로 연결하지 않는다.
                    if crop_quote and original_quote and crop_quote.bbox == original_quote.bbox:
                        items.append(item)
            except OllamaUnavailable:
                items = []
            accepted.extend(items)
            reports.append(ExtractionHandoff(sender="extraction", receiver="verification", round=round_no,
                                             target=target, status="candidate" if items else "no_candidate"))
        return {"raw_items": state.get("raw_items", []) + accepted, "retry_round": round_no,
                "retry_attempted": state.get("retry_attempted", []) + targets,
                "extraction_handoffs": state.get("extraction_handoffs", []) + reports,
                "events": [_ev("retry_region", f"{round_no}회차 영역 {len(targets)}건, 후보 {len(accepted)}건")]}
    return retry_region


def make_routes(settings: Settings):
    """질문(interrupt) 여부 결정. 사용자 행동으로 상태가 바뀔 수 있을 때만 묻고, 횟수에 상한을 둔다."""
    def can_ask(state: GraphState) -> bool:
        return state.get("ask_count", 0) < settings.max_interrupts

    def after_reconcile(state: GraphState) -> str:
        if state.get("retry_targets"):
            return "retry_region"
        issues = state.get("issues", [])
        # 마스킹 확인은 masking_review 에서만 묻는다. 확인되지 않은 문서가 남아 있으면(상한·보류) 되묻지 않고 보류로 종료한다.
        masking_blocked = any(i.kind == "masking_unconfirmed" for i in issues)
        ask = issues and not masking_blocked and not state.get("hold") and can_ask(state)
        return "ask_user" if ask else "applicability"

    def after_applicability(state: GraphState) -> str:
        app = state["applicability"]
        if state.get("issues"):  # 증빙 이슈 단계에서 이미 질문/종료가 정해졌다(보류·상한·마스킹 미확인) → 여기서 되묻지 않는다
            return "compute"
        resolvable_only = app.status is Applicability.NEEDS_CONFIRMATION and not app.has_terminal_reason()
        # 사용자가 풀 수 없는 사유(반환 조항 있음, 참고 모드 등)가 하나라도 있으면 묻지 않고 결과로 종료한다.
        return "ask_user" if resolvable_only and not state.get("hold") and can_ask(state) else "compute"
    return after_reconcile, after_applicability


# ----------------------------------------------------------------------------- ask_user (interrupt)
def ask_user(state: GraphState) -> dict:
    # interrupt 이전: 순수한 payload 조립만. (재개 시 이 줄부터 다시 실행된다)
    issues = state.get("issues", [])
    if issues:
        blocking = any(i.blocking for i in issues)
        payload = {"kind": "evidence_issue" if blocking else "choose_arrival",
                   "status": "ON_HOLD" if blocking else "ASKING",
                   "issues": [i.model_dump(mode="json") for i in issues],
                   "how_to_reply": "증빙을 추가(add_docs)하거나 값을 직접 입력(field_values)하세요. "
                                   "도달 증빙은 facts={'arrival_choice': 'skip'} 으로 건너뛸 수 있습니다. 지금은 못 채우면 hold=True."
                                   + (" 서비스 기간은 facts={'declared_promotions': [{'type': 'service_period', 'months': 3}]} 로 알리거나 "
                                      "총 이용일수에 서비스 기간이 포함되는지 facts={'contract_days_includes_service': true|false} 로 알리세요. "
                                      "건너뛰려면 facts={'promotion_choice': 'skip'} 입니다."
                                      if any(i.kind in {"choose_promotion", "choose_service_basis"} for i in issues) else "")}
    else:
        app = state["applicability"]
        payload = {"kind": "applicability_facts", "status": "ASKING",
                   "reasons": [r.model_dump(mode="json") for r in app.reasons],
                   "how_to_reply": "facts 로 업종·반환 사유·확인 사항을 입력하거나 증빙을 추가하세요. 지금은 못 채우면 hold=True."}
    payload["case_id"] = state["case_id"]
    payload["ask_count"] = state.get("ask_count", 0) + 1
    reply = interrupt(payload)
    # interrupt 이후: 재개 시 한 번만 실행되는 구간
    return {"incoming": UserReply.model_validate(reply), "ask_count": state.get("ask_count", 0) + 1,
            "events": [_ev("ask_user", f"사용자 응답 수신({payload['kind']})")]}


# ----------------------------------------------------------------------------- applicability
def _contract_review(state: GraphState, facts: UserFacts) -> RefundTermsReview:
    cdocs = [d for d in state.get("docs", []) if d.kind == "contract"]
    saved = state.get("contract_reviews", {})
    reviews = {
        doc.doc_id: saved.get(doc.doc_id) or review_contract_pages(
            [p for p in state.get("raw_pages", []) if p.doc_id == doc.doc_id])
        for doc in cdocs
    }
    if len(reviews) == 1 and facts.declared_total_pages is not None:
        doc_id = cdocs[0].doc_id
        # 문서 표기(OCR)와 사용자 입력은 따로 보관한다. 서로 다르면 어느 쪽도 우선하지 않고 보류한다(PAGE_COUNT_CONFLICT).
        reviews[doc_id] = reviews[doc_id].model_copy(update={"user_declared_total_pages": facts.declared_total_pages})
    # 문서별 입력: 문서 id 가 맞는 계약 문서에만 적용한다(없는 id 는 무시). 문서 표기와 다르면 PAGE_COUNT_CONFLICT.
    for doc_id, total in facts.declared_pages_by_doc.items():
        if doc_id in reviews:
            reviews[doc_id] = reviews[doc_id].model_copy(update={"user_declared_total_pages": total})
    findings = [review.extractor_found_refund_clause for review in reviews.values()]
    return RefundTermsReview(
        reviewed_pages=sorted({page for review in reviews.values() for page in review.reviewed_pages}),
        declared_total_pages=reviews[cdocs[0].doc_id].declared_total_pages if len(reviews) == 1 else None,
        user_declared_total_pages=reviews[cdocs[0].doc_id].user_declared_total_pages if len(reviews) == 1 else None,
        user_declares_all_pages_submitted=facts.user_declares_all_pages_submitted,
        extractor_found_refund_clause=True if any(findings) else
        False if findings and all(found is False for found in findings) else None,
        user_confirmed_absent=facts.user_confirmed_absent, user_confirmed_present=facts.user_confirmed_present,
        found_clause_kind=facts.found_clause_kind,
        documents=reviews)


def _deposit_needs_confirmation(case: Case, facts: UserFacts) -> bool:
    return facts.receipt_includes_deposit and not (
        case.paid_amount.status is FieldStatus.USER_STATED
        and facts.confirmed_amount_excluding_deposit is not None
        and facts.confirmed_amount_excluding_deposit == case.paid_amount.value
    )


def _app_facts(state: GraphState) -> ApplicabilityFacts:
    facts: UserFacts = state.get("user_facts") or UserFacts()
    case: Case = state["case"]
    start, days = case.contract_start.value, case.contract_days.value
    # 이용(유효)기간 마지막날: 계약서에 있으면 그것을, 기간제면 시작일 + 총일수 − 1(양 끝 포함 규약)로 계산한다.
    # 종료일이 충돌이면 일수로 대신 계산하지 않는다(충돌을 우회해 확정하게 되기 때문). 비어 있을 때만 계산한다.
    computed = start + timedelta(days=int(days) - 1) if start and days and case.contract_end.status is FieldStatus.MISSING else None
    end = case.contract_end.value or computed
    from refundkeeper.extract.industry_guess import outside_scope
    unsupported = outside_scope(state.get("masked_pages", []))
    return ApplicabilityFacts(
        industry=Industry.OTHER if unsupported else facts.industry, seller_is_sports_facility_operator=facts.seller_is_sports_facility_operator,
        return_reason=facts.return_reason, refund_terms_review=_contract_review(state, facts),
        usage_term_start=start, usage_term_end=end, version_resolution=facts.version_resolution,
        # 그 결과는 assumed_inputs 규칙에 따라 공식 값이 아닌 가정 기반 계산으로 표시된다.
        receipt_includes_deposit=_deposit_needs_confirmation(case, facts),
        membership_paused=facts.membership_paused, membership_transferred=facts.membership_transferred,
        prior_refund_received=facts.prior_refund_received, bundled_with_other_service=facts.bundled_with_other_service)


def applicability(state: GraphState) -> dict:
    app = check_applicability(_app_facts(state))
    return {"applicability": app, "events": [_ev("applicability", f"{app.status.value}: {sorted(app.codes())}")]}


# ----------------------------------------------------------------------------- compute
def assumed_inputs_of(case: Case, period: PeriodType | None = PeriodType.TERM) -> list[str]:
    """증빙 없이 사용자 진술만으로 채워진 입력 필드. 하나라도 있으면 결과는 공식 값이 될 수 없다."""
    assumed = [n for n in REQUIRED_BY_PERIOD[period] if getattr(case, n).status is FieldStatus.USER_STATED]
    arrived = case.termination_arrived_at
    # 도달 시각이 있는데 사용자 진술뿐이면(문서 증빙 등급이 없으면) 가정 입력이다.
    if arrived.value is not None and set(case.arrival_grades) <= {ArrivalGrade.USER_STATEMENT}:
        assumed.append("termination_arrived_at")
    return assumed


def make_compute(deps: Deps):
    def compute(state: GraphState) -> dict:
        src = get_registry().latest(RULE_ID)
        blocking = [i for i in state.get("issues", []) if i.blocking]
        if blocking:  # 보류: 금액 대신 부족한 사실 목록과 "무엇이 바뀌면 다시 계산 가능한지"
            res = RuleResult(rule_id=RULE_ID, rule_version=src.version, kind=ResultKind.OFFICIAL_APPLICABLE,
                             status="ON_HOLD", missing_facts=[i.message for i in blocking],
                             recompute_conditions=[i.unblock for i in blocking if i.unblock])
            return {"result": res, "deadlines": {}, "events": [_ev("compute", "보류: 증빙 이슈로 금액을 계산하지 않음")]}
        case: Case = state["case"]
        facts: UserFacts = state.get("user_facts") or UserFacts()
        req_date = case.termination_requested_at.value.date()
        arr_value = case.termination_arrived_at.value
        alternatives = {"requested_at": req_date}
        if arr_value is not None:
            alternatives["arrived_at"] = arr_value.date()
        basis = deps.settings.reason_date_basis
        basis_note = None
        if basis not in alternatives:  # 도달일 기준인데 도달 시각이 없으면 요청일로 대체하고 알린다
            basis_note = f"도달일 기준 설정이지만 해지 도달 시각이 없어 요청일 기준으로 계산했습니다."
            basis = "requested_at"
        period = period_type_of(case, facts)
        if period is PeriodType.SESSIONS:  # 횟수제: 금액은 날짜가 아니라 이용 횟수로 정해지고, 날짜는 개시 전/후 판단에만 쓴다
            calc = CalcFacts(fee=case.paid_amount.value, period_type=PeriodType.SESSIONS,
                             reason_date=alternatives[basis], date_basis=basis, first_use_date=case.first_visit.value,
                             used_sessions=case.used_sessions.value, total_sessions=case.contract_sessions.value)
        else:
            calc = CalcFacts(fee=case.paid_amount.value, period_type=PeriodType.TERM,
                             usage_start_date=case.contract_start.value, reason_date=alternatives[basis],
                             date_basis=basis, reason_date_alternatives=alternatives,
                             total_days=case.contract_days.value)
        # 가입 프로모션: 공식 금액은 그대로 두고, 입력 하나만 바꾼 변형을 병기한다(promotion_plan 참고). 프로모션이 없으면 계획이 비어 있다.
        plan = plan_promotions(
            case.promotions, is_term=period is not PeriodType.SESSIONS, start=case.contract_start.value,
            total_days=case.contract_days.value, includes_service=facts.contract_days_includes_service,
            fee=case.paid_amount.value, service_denominator=deps.settings.service_period_denominator,
            gift_deduction=deps.settings.gift_deduction, payback_treatment=deps.settings.payback_treatment)
        if plan.headline_total_days is not None:
            calc = calc.model_copy(update={"total_days": plan.headline_total_days})
        if plan.total_days_alternatives:
            calc = calc.model_copy(update={"total_days_alternatives": plan.total_days_alternatives})
        app, res = evaluate_gym_refund(_app_facts(state), calc, deps.settings,
                                       contract_day_policy=facts.contract_day_policy)
        # 공식 금액이 없는 요가·필라테스는 참고 금액이 기준이다(변형도 참고 금액의 변형이며 공식 금액이 아니다).
        base_amount = res.amount_exact if res.amount_exact is not None else res.reference_amount_exact
        if base_amount is not None:
            for label, alt_fee in plan.fee_alternatives.items():   # 결제액만 바꾼 변형(페이백 차감)
                _, alt = evaluate_gym_refund(_app_facts(state),
                                             calc.model_copy(update={"fee": alt_fee, "total_days_alternatives": {}}),
                                             deps.settings, contract_day_policy=facts.contract_day_policy)
                alt_amount = alt.amount_exact if alt.amount_exact is not None else alt.reference_amount_exact
                if alt_amount is not None:
                    res.promotion_variants[label] = alt_amount
            if plan.gift_value is not None:   # 사은품 가치만 뺀 변형. 음수면 값을 만들지 않고 알린다.
                if base_amount - plan.gift_value >= 0:
                    res.promotion_variants["gift_value_deducted"] = base_amount - plan.gift_value
                else:
                    res.notes.append("사은품 가치가 환급액보다 커서 공제 변형 금액을 만들지 않았습니다.")
        res.notes.extend(plan.notes)
        res.recompute_conditions.extend(plan.recompute_conditions)
        # TODO(질문): 반환사유 발생일을 해지 요청일로 볼지 도달일로 볼지는 법적으로 정하지 않았다. 두 기준을 모두 계산해 보여준다.
        res.notes.append(f"반환사유 발생일 기준: {basis}(법적으로 어느 날짜가 맞는지는 확인 필요, TODO).")
        if basis_note:
            res.notes.append(basis_note)
        # 가정 입력이 있으면 공식 값으로 나가지 못한다. 설정이 사용자 진술 기반 서비스 기간으로 분모를 골랐다면 그것도 가정이다.
        mark_assumptions(res, list(assumed_inputs_of(case, period)) + (["promotions"] if plan.headline_user_stated else []))
        # 제21조의3 기한: 같은 날짜 필드를 쓰되 기준별로 계산한다(ASSUMPTIONS 는 DeadlineInfo 에 그대로 노출).
        deadlines = {label: build_deadline_info(app, d, user_requested_reply_date=facts.user_requested_reply_date)
                     for label, d in alternatives.items()}
        return {"result": res, "deadlines": deadlines, "events": [_ev("compute", f"{res.kind.value}/{res.status}")]}
    return compute


# ----------------------------------------------------------------------------- seller_formula_check
def seller_formula_check(state: GraphState) -> dict:
    case, facts = state["case"], state["user_facts"]
    seller = check_seller(case, period_type_of(case, facts), facts.industry)
    contract = contract_reference(case, personal_cancellation=facts.return_reason is ReturnReason.PERSONAL)
    return {"seller_formula": seller, "contract_reference": contract,
            "events": [_ev("seller_formula_check", seller.status)]}


# ----------------------------------------------------------------------------- verify_result
def verify_result(state: GraphState) -> dict:
    """계산 결과의 사후 검증. 하나라도 실패하면 금액을 내지 않는다."""
    res: RuleResult = state["result"].model_copy(deep=True)
    app = state["applicability"]
    case: Case = state["case"]
    checks: list[tuple[str, bool]] = [("규칙 ID·버전 포함", bool(res.rule_id and res.rule_version))]
    if res.amount_exact is not None:
        fee = case.paid_amount.value
        checks += [
            ("금액은 공식 또는 가정 라벨 결과에만, APPLICABLE·막는 이슈 없음일 때만",
             res.kind in (ResultKind.OFFICIAL_APPLICABLE, ResultKind.ASSUMPTION_BASED)
             and app.status is Applicability.APPLICABLE and not any(i.blocking for i in state.get("issues", []))),
            ("가정 입력이 있으면 공식 값(official_applicable)이 아니다",
             not (res.assumed_inputs and res.kind is ResultKind.OFFICIAL_APPLICABLE)),
            ("assumption_based 는 가정 입력이 있을 때만", res.kind is not ResultKind.ASSUMPTION_BASED or bool(res.assumed_inputs)),
            ("원 미만 처리 전후 차이 ≤ 1원", res.amount_rounded is not None and abs(res.amount_rounded - res.amount_exact) <= 1),
            ("환급액 ≤ 이용료 + 위약금", fee is not None and res.amount_exact <= Decimal(fee) * (1 + PENALTY_RATE)),
            ("rounding_note 존재", bool(res.rounding_note)),
        ]
        for name in required_fields(period_type_of(case, state.get("user_facts") or UserFacts())):
            f = getattr(case, name)
            if f.status is FieldStatus.CONFIRMED:
                checks.append((f"{name} 근거 좌표 연결", bool(f.evidence) and all(e.bbox for e in f.evidence)))
    if res.kind in (ResultKind.CONTRACT_LITERAL, ResultKind.REFERENCE_ONLY):
        checks.append(("참고·계약서 분기는 공식 금액 없음", res.amount_exact is None))
    if res.reference_amount_exact is not None:
        fee = case.paid_amount.value
        checks += [
            ("참고 금액은 reference_only 결과에서만", res.kind is ResultKind.REFERENCE_ONLY),
            ("참고 금액이 있어도 공식 금액 필드는 비어 있음", res.amount_exact is None and res.amount_rounded is None),
            ("참고 금액에 출처·한계 문구 존재", bool(res.reference_basis) and bool(res.rounding_note)),
            ("참고 원 미만 처리 전후 차이 ≤ 1원",
             res.reference_amount_rounded is not None and abs(res.reference_amount_rounded - res.reference_amount_exact) <= 1),
            ("참고 환급액 ≤ 이용료 + 위약금", fee is not None and res.reference_amount_exact <= Decimal(fee) * (1 + PENALTY_RATE)),
        ]
    failed = [n for n, ok in checks if not ok]
    if failed:
        res.amount_exact = res.amount_rounded = None
        res.reference_amount_exact = res.reference_amount_rounded = None
        res.status = "VERIFICATION_FAILED"
        res.missing_facts.append(f"계산 결과 검증 실패: {failed}")
    return {"result": res, "verification": {"ok": not failed, "checks": [{"name": n, "ok": ok} for n, ok in checks]},
            "events": [_ev("verify_result", "통과" if not failed else f"실패: {failed}")]}


# ----------------------------------------------------------------------------- draft
def draft(state: GraphState) -> dict:
    facts = state["user_facts"]
    options = {}  # 기본 경로의 호출 형태는 그대로 두고, 선택·상담 안내가 있을 때만 추가 문서를 요청한다
    if facts.want_certified_mail:
        options["certified_mail"] = True
    if facts.consultation_guided:
        options["consultation_guided"] = True
    if state["result"].status in {"ON_HOLD", "NEEDS_CONFIRMATION"}:
        options["hold_reasons"] = (
            *(i.field for i in state.get("issues", []) if i.blocking),
            *(r.code for r in state["applicability"].reasons),
        )
    drafts = make_drafts(state["case"], len(state.get("history", [])) + 1, state["result"],
                         state["seller_formula"], state["contract_reference"],
                         facts.user_requested_reply_date, industry=facts.industry, **options)
    return {"drafts": drafts, "events": [_ev("draft", f"초안 {len(drafts)}건 작성")]}


def validate_drafts(state: GraphState) -> dict:
    review = review_drafts(state["drafts"], case=state["case"], version=len(state.get("history", [])) + 1,
                           result=state["result"], seller=state["seller_formula"], contract=state["contract_reference"],
                           reply_date=state["user_facts"].user_requested_reply_date,
                           certified_mail=state["user_facts"].want_certified_mail,
                           consultation_guided=state["user_facts"].consultation_guided,
                           industry=state["user_facts"].industry)
    codes = sorted({finding.code for finding in review.findings})
    return {"draft_review": review, "drafts": state["drafts"] if review.passed else [],
            "events": [_ev("validate_drafts", "초안 검증 통과" if review.passed else f"초안 보류: {codes}")]}


# ----------------------------------------------------------------------------- version_snapshot
def _fingerprint(state: GraphState) -> str:
    case = state["case"].model_dump(mode="json")
    case.pop("version", None)
    blob = {"case": case, "facts": state["user_facts"].model_dump(mode="json"),
            "app": state["applicability"].model_dump(mode="json"), "result": state["result"].model_dump(mode="json"),
            "issues": [i.model_dump(mode="json") for i in state.get("issues", [])],
            "documents": [p.model_dump(mode="json")
                          for p in state.get("raw_pages") or state.get("masked_pages", [])],
            "seller": state["seller_formula"].model_dump(mode="json"),
            "contract": state["contract_reference"].model_dump(mode="json"),
            "deadlines": {k: v.model_dump(mode="json") for k, v in state.get("deadlines", {}).items()},
            "draft_review": state["draft_review"].model_dump(mode="json")}
    if handoffs := state.get("extraction_handoffs"):
        blob["extraction_handoffs"] = [item.model_dump(mode="json") for item in handoffs]
    if fallbacks := state.get("cli_fallbacks"):
        blob["cli_fallbacks"] = fallbacks
    if reviews := state.get("contract_reviews"):
        blob["contract_reviews"] = {doc_id: review.model_dump(mode="json") for doc_id, review in reviews.items()}
    return hashlib.sha256(json.dumps(blob, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def version_snapshot(state: GraphState) -> dict:
    """증빙·입력이 바뀌어 결과가 달라지면 새 버전을 쌓는다. 이전 버전의 계산·초안은 history 에 그대로 남는다."""
    history = state.get("history", [])
    fp = _fingerprint(state)
    if history and history[-1].fingerprint == fp:
        previous = history[-1]
        return {"case": previous.case, "drafts": previous.drafts, "draft_review": previous.draft_review,
                "ask_count": 0, "masking_prompts": 0, "retry_doc_ids": [],
                "events": [_ev("version_snapshot", f"변경 없음(v{previous.version} 유지)")]}
    version = len(history) + 1
    case = state["case"].model_copy(update={"version": version})
    snap = Snapshot(version=version, created_at=datetime.now(timezone.utc).isoformat(), fingerprint=fp, case=case,
                    user_facts=state["user_facts"], applicability=state["applicability"], result=state["result"],
                    drafts=state.get("drafts", []), draft_review=state["draft_review"], issues=state.get("issues", []),
                    extraction_handoffs=state.get("extraction_handoffs", []),
                    cli_fallbacks=state.get("cli_fallbacks", {}),
                    seller_formula=state["seller_formula"], contract_reference=state["contract_reference"],
                    deadlines=state.get("deadlines", {}), evidence_log=state.get("evidence_log", []))
    return {"case": case, "history": [snap], "ask_count": 0, "masking_prompts": 0, "retry_doc_ids": [],
            "events": [_ev("version_snapshot", f"v{version} 저장")]}
