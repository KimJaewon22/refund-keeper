"""증빙에서 확인한 값과 사용자가 직접 알려 준 값을 맞춰 보는 모듈(학원 전용, 계산하지 않는다).

원칙
- 두 값을 따로 보존한다. 사용자 진술이 증빙을 말없이 덮어쓰지 않는다.
- 같은 뜻의 값(예: "6시간"과 "6", "372,000원"과 "372000")은 정규화한 뒤 비교한다.
- 증빙에 없는 값은 사용자 진술이 채운다(출처는 '사용자 진술'로 표시).
- 증빙과 사용자 값이 다르면 충돌이다. 사용자가 어느 쪽이 맞는지 고르기 전에는 금액을 확정하지 않는다.
- 사용자가 고른 기록은 그때의 두 값(정규화)과 함께 저장한다. 새 증빙이 들어와 값이 바뀌면 그 기록은 무효가 되어 다시 묻는다.
"""
from dataclasses import dataclass, field

from refundkeeper.extract.hagwon_facts import mode_from_text, parse_hours, provider_from_text
from refundkeeper.extract.pipeline import parse_amount, parse_date, parse_datetime

# 사용자에게 보이는 한국어 이름과 단위(내부 필드명은 화면·문서에 노출하지 않는다)
FIELD_LABELS = {
    "provider_type": "시설 구분", "lesson_mode": "수강 방식", "return_reason": "환불 사유",
    "period_within_one_month": "교습기간 1개월 이내 여부",
    "paid_amount": "납부한 교습비", "course_start": "교습 시작일", "course_end": "교습 종료일",
    "total_lesson_hours": "총 교습시간", "elapsed_lesson_hours": "이미 수강한 교습시간",
    "termination_requested_at": "수강 포기(환불 요청) 일시", "unable_from": "교습을 제공할 수 없게 된 날",
}
SOURCE_EVIDENCE = "증빙에서 확인"
SOURCE_USER = "사용자가 직접 알려 준 값(증빙으로 확인되지 않음)"
SOURCE_USER_FILL = "사용자가 직접 알려 준 값(증빙에 없어 보완)"
SOURCE_USER_CHOSEN = "사용자가 증빙과 다른 값을 직접 선택"
SOURCE_EVIDENCE_CHOSEN = "증빙 값을 사용자가 확인"
SOURCE_CANDIDATE_PICKED = "증빙끼리 값이 달라 사용자가 증빙 후보 중 선택"
CHOICE_EVIDENCE, CHOICE_USER = "evidence", "user"


def label(field_name: str) -> str:
    return FIELD_LABELS.get(field_name, "확인이 필요한 항목")


def normalize(field_name: str, text: str | None) -> str | None:
    """비교용 정규화. 해석하지 못하면 None(같다고 말하지 않는다)."""
    if text is None or not str(text).strip():
        return None
    text = str(text)
    if field_name == "paid_amount":
        value = parse_amount(text)
        return str(value) if value is not None else None
    if field_name in ("total_lesson_hours", "elapsed_lesson_hours"):
        value = parse_hours(text)
        return format(value.normalize(), "f") if value is not None else None
    if field_name in ("course_start", "course_end", "unable_from"):
        value = parse_date(text)
        return value.isoformat() if value else None
    if field_name == "termination_requested_at":
        value = parse_datetime(text)
        if value:
            return value.isoformat(timespec="minutes")
        day = parse_date(text)
        return day.isoformat() if day else None
    if field_name == "provider_type":
        value = provider_from_text(text)
        return value.value if value else None
    if field_name == "lesson_mode":
        value = mode_from_text(text)
        return value.value if value else None
    return " ".join(text.split())


def display(field_name: str, text: str | None) -> str:
    """사람이 읽는 값(단위 포함). 해석하지 못하면 입력 원문을 그대로 보여 준다."""
    norm = normalize(field_name, text)
    if norm is None:
        return str(text or "").strip() or "미확인"
    if field_name == "paid_amount":
        return f"{int(norm):,}원"
    if field_name in ("total_lesson_hours", "elapsed_lesson_hours"):
        return f"{norm}시간"
    return norm if field_name not in ("course_start", "course_end", "unable_from", "termination_requested_at") else norm.replace("T", " ")


@dataclass
class ValueConflict:
    field: str
    evidence_value: str
    user_value: str

    def as_dict(self) -> dict:
        return {"field": self.field, "label": label(self.field), "evidence_value": self.evidence_value, "user_value": self.user_value,
                "evidence_display": display(self.field, self.evidence_value),
                "user_display": display(self.field, self.user_value)}


@dataclass
class EvidenceDisagreement:
    """증빙 둘 이상이 서로 다른 값을 가리키는 항목(누락과 다른 상태). 모든 후보와 출처를 보존한다."""
    field: str
    candidates: list[dict]            # [{"value": 원문 값, "display": 단위 포함 값, "source": 출처 문구}]
    user_value: str | None = None     # 사용자가 알려 준 값(어느 후보와도 맞지 않을 수 있다)

    def as_dict(self) -> dict:
        return {"field": self.field, "label": label(self.field), "candidates": self.candidates,
                "user_value": self.user_value, "user_display": display(self.field, self.user_value) if self.user_value else None}


@dataclass
class Reconciled:
    doc: dict[str, str]                                    # 계산에 쓸 값(충돌이 있으면 증빙 값을 두고 금액은 확정하지 않는다)
    conflicts: list[ValueConflict] = field(default_factory=list)
    disagreements: list[EvidenceDisagreement] = field(default_factory=list)   # 증빙끼리 충돌, 아직 해소되지 않은 항목
    sources: dict[str, str] = field(default_factory=dict)  # 필드 → 출처 문구
    user_stated: list[str] = field(default_factory=list)   # 증빙 없이 사용자 진술이 쓰인 필드
    log: list[str] = field(default_factory=list)           # 사람이 읽는 처리 기록(버전 이력용)


def make_resolution(field_name: str, choice: str, evidence_value: str, user_value: str) -> dict:
    """충돌 해소 기록. 선택 당시의 두 값(정규화)을 함께 남겨 이후 증빙이 바뀌면 무효로 만든다."""
    return {"choice": choice, "evidence_norm": normalize(field_name, evidence_value) or str(evidence_value).strip(),
            "user_norm": normalize(field_name, user_value) or str(user_value).strip()}


def reconcile(evidence_doc: dict[str, str], user_values: dict[str, str], resolutions: dict[str, dict] | None = None,
              elapsed_timetable: str | None = None, candidates: dict[str, list[dict]] | None = None) -> Reconciled:
    resolutions = resolutions or {}
    candidates = candidates or {}
    doc = dict(evidence_doc)
    out = Reconciled(doc=doc)
    for name in doc:
        out.sources[name] = SOURCE_EVIDENCE
    for name, options in candidates.items():
        # 증빙끼리 다른 값이 있으면 계산에 쓰지 않는다. 사용자 진술이 증빙 후보 중 하나와 같을 때만 그 후보를 골라 기록한다.
        stated = str(user_values.get(name) or "").strip() or None
        match = None
        if stated is not None:
            stated_norm = normalize(name, stated)
            match = next((c for c in options if stated_norm is not None and normalize(name, c["value"]) == stated_norm), None)
        if match is not None:
            doc[name] = match["value"]
            out.sources[name] = f"{SOURCE_CANDIDATE_PICKED}({match['source']})"
            others = ", ".join(f"{c['display']}({c['source']})" for c in options if c is not match)
            out.log.append(f"{label(name)}: 증빙끼리 값이 달라 사용자가 {match['display']}({match['source']})을 선택했습니다. 선택하지 않은 값: {others}.")
        else:
            out.disagreements.append(EvidenceDisagreement(name, options, stated))
    for name, user_value in user_values.items():
        if name in candidates:
            continue
        if not user_value or not str(user_value).strip():
            continue
        evidence_value = evidence_doc.get(name)
        if evidence_value is None and name == "elapsed_lesson_hours":
            evidence_value = elapsed_timetable        # 시간표에서 읽은 경과시간도 증빙이다
        if evidence_value is None:
            doc[name] = user_value
            out.sources[name] = SOURCE_USER_FILL
            out.user_stated.append(name)
            continue
        ev_norm, us_norm = normalize(name, evidence_value), normalize(name, user_value)
        if ev_norm is not None and ev_norm == us_norm:
            out.sources[name] = SOURCE_EVIDENCE        # 같은 값: 사용자 진술이 아니라 증빙으로 본다
            continue
        ev_key = ev_norm or str(evidence_value).strip()
        us_key = us_norm or str(user_value).strip()
        picked = resolutions.get(name)
        if picked and picked.get("evidence_norm") == ev_key and picked.get("user_norm") == us_key:
            if picked.get("choice") == CHOICE_USER:
                doc[name] = user_value
                out.sources[name] = SOURCE_USER_CHOSEN
                out.user_stated.append(name)
                out.log.append(f"{label(name)}: 증빙 {display(name, evidence_value)}과 사용자 진술 {display(name, user_value)}이 달라 "
                               "사용자가 진술 값을 선택했습니다(증빙으로 확인된 값이 아닙니다).")
            else:
                out.sources[name] = SOURCE_EVIDENCE_CHOSEN
                out.log.append(f"{label(name)}: 증빙 {display(name, evidence_value)}과 사용자 진술 {display(name, user_value)}이 달라 "
                               "사용자가 증빙 값을 선택했습니다.")
            continue
        out.conflicts.append(ValueConflict(name, str(evidence_value), str(user_value)))
    return out
