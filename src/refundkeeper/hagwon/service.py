"""학원·교습소 제한 범위 흐름(헬스장 그래프와 분리). 모델 호출은 호출자가 하고, 여기서는 코드가 전부 검증·계산한다.

흐름: 모델이 낸 항목 → 인용·값·문서 종류·줄 라벨 검증(hagwon_pipeline) → 사용자 진술과 합쳐 HagwonFacts → 엔진 → 질문·초안·체크리스트.
settings.hagwon_enabled 가 꺼져 있으면 호출을 거부한다(독립 비활성화). 법적 결론·승소 가능성·판례 인용은 하지 않는다.
"""
from dataclasses import dataclass, field

from refundkeeper.money import josa
from refundkeeper.config import Settings
from refundkeeper.extract.hagwon_facts import build_hagwon_facts
from refundkeeper.extract.hagwon_pipeline import verify_hagwon_items
from refundkeeper.extract.ocr import OcrPage
from refundkeeper.extract.vlm import RawItem
from refundkeeper.hagwon.reconcile import CHOICE_EVIDENCE, CHOICE_USER, Reconciled, display, label, reconcile
from refundkeeper.rules.hagwon_engine import evaluate_hagwon_refund
from refundkeeper.schemas.hagwon import HagwonOutcome, HagwonReason
from refundkeeper.schemas.result import RuleResult

SCOPE_NOTICE = ("교습기간 1개월 이내 본인 수강 포기, 교습 시작 전 포기, 교습 제공 불가(교습소 폐지·정지명령 등)만 계산합니다. "
                "독서실·1개월 초과·원격교습·개인과외교습자·학습자 격리는 금액 없이 안내만 합니다.")
DISCLAIMER = "학원법 시행령 별표 4를 코드로 옮긴 계산이며 법률 전문가 검토 전입니다. 법적 판단이 아니고 결과를 보장하지 않습니다."

# 필드 → 사용자에게 묻는 문장과 답 형식. 증빙에서 못 읽은 값만 묻는다.
QUESTIONS = {
    "provider_type": ("시설 구분이 학원인가요, 교습소인가요?", "choice", ["academy", "gyosupso"]),
    "return_reason": ("환불을 요청하는 사유가 무엇인가요?", "choice", [r.value for r in HagwonReason]),
    "period_within_one_month": ("교습기간이 1개월 이내인가요?", "yesno", []),
    "paid_amount": ("실제로 납부한 교습비는 얼마인가요?", "text", []),
    "course_start": ("교습 시작일을 알려 주세요.", "text", []),
    "course_end": ("교습 종료일을 알려 주세요.", "text", []),
    "total_lesson_hours": ("총 교습시간(시간 단위)을 알려 주세요.", "text", []),
    "elapsed_lesson_hours": ("출석부 기준으로 이미 수강한 교습시간(시간 단위)을 알려 주세요.", "text", []),
    "termination_requested_at": ("수강 포기(환불 요청)를 한 일시를 알려 주세요.", "text", []),
    "unable_from": ("학원이 교습을 제공할 수 없게 된 날을 알려 주세요.", "text", []),
}
CHECKLIST = {
    HagwonReason.LEARNER_WITHDRAWAL: ["수강 신청서(교습기간·총 교습시간)", "결제 영수증", "출석부 또는 시간표(경과한 교습시간)", "수강 포기·환불 요청 기록"],
    HagwonReason.PROVIDER_UNABLE: ["수강 신청서(교습기간)", "결제 영수증", "사업자 답변 또는 폐지·정지 통지(교습 불가 시작일)", "환불 요청 기록"],
}


@dataclass
class HagwonReport:
    decision: str
    hold_reasons: list[str]
    missing: list[str]
    messages: list[str]
    result: RuleResult | None
    reference_amounts: dict
    questions: list[dict] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)
    draft: str | None = None
    evidence_disagreements: list[dict] = field(default_factory=list)   # 증빙끼리 값이 달라 해소되지 않은 항목(후보·출처 포함)
    value_conflicts: list[dict] = field(default_factory=list)   # 증빙 값과 사용자 진술이 다른 항목(해소 전에는 금액을 확정하지 않는다)
    sources: list[dict] = field(default_factory=list)           # 계산에 쓴 값의 한국어 이름·값·출처
    reconcile_log: list[str] = field(default_factory=list)      # 충돌 해소 기록
    user_stated: list[str] = field(default_factory=list)        # 증빙 없이 사용자 진술이 계산에 쓰인 항목(내부 필드명, 화면은 한국어로 바꿔 보인다)
    notices: list[str] = field(default_factory=lambda: [SCOPE_NOTICE, DISCLAIMER])


class HagwonDisabled(RuntimeError):
    """학원 기능이 꺼져 있다(settings.hagwon_enabled=False)."""


def _questions(outcome: HagwonOutcome, conflicts: list[str]) -> list[dict]:
    names = list(dict.fromkeys([*outcome.missing, *conflicts]))
    out = []
    for name in names:
        text, kind, choices = QUESTIONS.get(name, (f"{name} 값을 알려 주세요.", "text", []))
        out.append({"field": name, "question": text, "answer_type": kind, "choices": choices,
                    "why": "증빙에서 확인하지 못했습니다." if name in outcome.missing else "증빙에서 서로 다른 값이 읽혀 확정하지 않았습니다."})
    return out


SOURCE_FIELDS = ("paid_amount", "course_start", "course_end", "total_lesson_hours", "elapsed_lesson_hours",
                 "termination_requested_at", "unable_from")


def _source_rows(rec: Reconciled) -> list[dict]:
    return [{"label": label(name), "value": display(name, rec.doc[name]), "source": rec.sources.get(name, "")}
            for name in SOURCE_FIELDS if name in rec.doc]


CANDIDATE_KIND = {"contract": "수강신청서·계약서", "receipt": "영수증·결제내역", "termination_notice": "환불 요청 기록",
                  "seller_reply": "학원 답변", "message_capture": "문자·채팅 캡처", "other": "출석부·시간표 등"}


def _disagreement_questions(rec: Reconciled) -> list[dict]:
    out = []
    for item in rec.disagreements:
        listed = " / ".join(f"{c['display']}({c['source']})" for c in item.candidates)
        stated = ""
        if item.user_value:
            stated = f" 알려 주신 {josa(display(item.field, item.user_value), '은', '는')} 어느 증빙과도 같지 않아 쓰지 않았어요."
        out.append({"field": item.field, "answer_type": "text", "choices": [],
                    "question": f"{josa(label(item.field), '이', '가')} 증빙마다 달라요: {listed}.{stated} 위 값 중 맞는 값을 입력하거나, 정정된 증빙을 올려 주세요.",
                    "why": "증빙끼리 다른 값은 말씀만으로 바꾸지 않고, 증빙에 있는 값 중에서만 고르게 해요."})
    return out


def _conflict_questions(rec: Reconciled) -> list[dict]:
    out = []
    for conflict in rec.conflicts:
        info = conflict.as_dict()
        out.append({
            "field": f"resolve:{conflict.field}", "answer_type": "choice", "choices": [CHOICE_EVIDENCE, CHOICE_USER],
            "choice_labels": {CHOICE_EVIDENCE: f"증빙의 값({info['evidence_display']})이 맞아요",
                              CHOICE_USER: f"제가 알려 드린 값({info['user_display']})이 맞아요"},
            "question": f"{josa(info['label'], '이', '가')} 증빙에서는 {info['evidence_display']}, 직접 알려 주신 값은 {info['user_display']}로 서로 달라요. 어느 쪽이 맞나요?",
            "why": "서로 다른 값이 있으면 금액을 확정하지 않고, 고르신 값과 출처를 기록해 둬요."})
    return out


def _draft(outcome: HagwonOutcome, user: dict, rec: Reconciled) -> str | None:
    if outcome.decision != "COMPLETE" or outcome.result is None:
        return None
    r = outcome.result
    doc = rec.doc
    reason = ("학습자 본인 사정으로 수강을 포기하게 되어" if user.get("return_reason") == HagwonReason.LEARNER_WITHDRAWAL.value
              else "귀 학원(교습소)이 교습을 제공할 수 없게 되어")
    paid = display("paid_amount", doc["paid_amount"]) if doc.get("paid_amount") else "미확인"
    lines = ["교습비 반환 요청서(초안 — 사실과 다르면 고쳐서 사용하세요)", "",
             f"{reason} 이미 납부한 교습비의 반환을 요청합니다.",
             f"- 납부한 교습비: {paid}",
             f"- 학원법 시행령 별표 4 기준으로 산출한 금액: {r.amount_rounded:,}원",
             f"- 계산식: {r.formula}", "",
             "위 금액이 맞는지 확인해 주시고, 다르다면 산정 근거(경과 교습시간 기준 등)를 알려 주세요.",
             "학원법 시행령 제18조제3항은 반환사유 발생일부터 5일 이내 반환하도록 정하고 있습니다(조문 원문을 확인한 뒤 사용하세요).", ""]
    rows = _source_rows(rec)
    if rows:
        lines += ["계산에 사용한 값과 출처"] + [f"- {x['label']}: {x['value']} ({x['source']})" for x in rows] + [""]
    stated = [label(n) for n in rec.user_stated]
    if stated:
        lines += [f"※ 다음 값은 증빙이 아니라 제가 직접 알려 드린 내용입니다: {', '.join(stated)}", ""]
    lines += [f"※ {DISCLAIMER}"]
    return "\n".join(lines)


def analyze_hagwon_case(settings: Settings, user: dict, kinds: dict[str, str], raw_items: list[RawItem],
                        ocr_pages: list[OcrPage], user_values: dict[str, str] | None = None,
                        resolutions: dict[str, dict] | None = None) -> HagwonReport:
    if not settings.hagwon_enabled:
        raise HagwonDisabled("학원 기능이 꺼져 있습니다(HAGWON_ENABLED).")
    verified = verify_hagwon_items(kinds, raw_items, ocr_pages)
    candidates = {name: [{"value": text, "display": display(name, text),
                          "source": f"{CANDIDATE_KIND.get(kinds.get(ev.doc_id, ''), '문서')} {ev.page}쪽"} for text, ev in options]
                  for name, options in verified.candidates.items()}
    rec = reconcile(verified.doc, {k: v for k, v in (user_values or {}).items() if v}, resolutions, verified.elapsed_timetable, candidates)
    conflicts = [c for c in verified.conflicts if c not in rec.doc]   # 증빙끼리 다른 값은 사용자가 알려 주면 그 값으로 확정한다
    facts = build_hagwon_facts(user, rec.doc, verified.elapsed_timetable)
    outcome = evaluate_hagwon_refund(facts, settings)
    reason = facts.return_reason
    value_conflicts = [c.as_dict() for c in rec.conflicts]
    disagreements = [d.as_dict() for d in rec.disagreements]
    if disagreements and outcome.decision != "GUIDANCE":
        # 증빙끼리 다른 값은 사용자 진술로 덮어쓰지 않는다. 후보 중 하나를 고르거나 정정 근거를 더 올려야 금액과 요청문이 만들어진다.
        names = ", ".join(d["label"] for d in disagreements)
        return HagwonReport(
            decision="HOLD", hold_reasons=["EVIDENCE_DISAGREEMENT"], missing=[],
            messages=[f"증빙끼리 값이 달라 금액을 확정하지 않았어요({names}). 아래 값 중 맞는 것을 알려 주시거나, 정정된 증빙을 더 올려 주세요."],
            result=None, reference_amounts={}, questions=_disagreement_questions(rec), conflicts=conflicts, rejected=verified.rejected,
            checklist=CHECKLIST.get(reason, []), draft=None, evidence_disagreements=disagreements, value_conflicts=value_conflicts,
            sources=_source_rows(rec), reconcile_log=rec.log, user_stated=list(rec.user_stated))
    if value_conflicts and outcome.decision != "GUIDANCE":
        names = ", ".join(c["label"] for c in value_conflicts)
        return HagwonReport(
            decision="HOLD", hold_reasons=["VALUE_CONFLICT"], missing=[],
            messages=[f"증빙에서 확인한 값과 직접 알려 주신 값이 달라 금액을 확정하지 않았어요({names}). 어느 쪽이 맞는지 알려 주세요."],
            result=None, reference_amounts={}, questions=_conflict_questions(rec), conflicts=conflicts, rejected=verified.rejected,
            checklist=CHECKLIST.get(reason, []), draft=None, value_conflicts=value_conflicts, sources=_source_rows(rec),
            reconcile_log=rec.log, user_stated=list(rec.user_stated))
    return HagwonReport(
        decision=outcome.decision, hold_reasons=outcome.hold_reasons, missing=outcome.missing, messages=outcome.messages,
        result=outcome.result, reference_amounts=outcome.reference_amounts,
        questions=_questions(outcome, conflicts) if outcome.decision == "HOLD" else [],
        conflicts=conflicts, rejected=verified.rejected,
        checklist=CHECKLIST.get(reason, []) if outcome.decision != "GUIDANCE" else [],
        draft=_draft(outcome, user, rec), sources=_source_rows(rec), reconcile_log=rec.log,
        user_stated=list(rec.user_stated))
