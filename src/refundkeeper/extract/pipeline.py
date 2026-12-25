"""증빙 처리 파이프라인: 로컬 OCR → 마스킹(+비교 로그) → (마스킹본만) VLM 추출 → 값·quote 검증 → Field 연결.

설계 원칙
- VLM 은 마스킹된 이미지·텍스트만 본다. quote 검증과 근거 좌표는 마스킹 전 OCR 원문 기준이다.
- VLM 이 준 값은 코드가 다시 파싱해 quote 안의 값과 대조한다. 불일치하면 CONFLICT.
- 같은 필드에 서로 다른 값이 검증되면 CONFLICT 로 두고 값을 확정하지 않는다.
"""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pydantic import BaseModel
from pydantic import Field as PField

from refundkeeper.extract.field_semantics import (
    INSTRUCTION_LIKE,
    NO_CUE,
    NOT_ALLOWED,
    check_doc_kind,
    check_instruction_shape,
    check_line_cue,
    check_model_label,
    compact_label,
)
from refundkeeper.extract.masking import ManualMaskRegion, MaskingReport, mask_image, mask_page
from refundkeeper.extract.ocr import OcrEngine, OcrPage
from refundkeeper.extract.quotes import locate_for_field, locate_quote
from refundkeeper.extract.vlm import RawItem, VlmAdapter
from refundkeeper.schemas.case import ArrivalGrade, Case, DeductionItem, Document
from refundkeeper.schemas.field import Evidence, Field, FieldStatus

_DATE = re.compile(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})")
_TIME = re.compile(r"(\d{1,2})\s*[:시]\s*(\d{2})")


# 현실적인 상한: 이보다 큰 값은 OCR 오류·조작으로 보고 값으로 쓰지 않는다(unparsable → MISSING/CONFLICT 로 남는다).
MAX_AMOUNT = Decimal(10) ** 12   # 1조 원
MIN_YEAR, MAX_YEAR = 2000, 2100
MAX_COUNT_DIGITS = 6             # 일수·횟수는 6자리까지(파이썬 int 변환 길이 제한 예외도 함께 막는다)
_NEGATIVE = re.compile(r"(?<![\w])[-−–]\s*₩?\s*\d")  # 앞이 단어 문자가 아닌 마이너스: "-5,000원"
_AMOUNT_NUMBER = re.compile(r"\d{1,3}(?:\s*,\s*\d{3})+|\d{1,3}(?:[ \t]+\d{3})+|\d+")


def parse_amount(s: str) -> Decimal | None:
    # 취소·환불 줄의 음수는 부호가 사라져 양수 결제액으로 읽히면 안 된다.
    if _NEGATIVE.search(s):
        return None
    numbers = list(_AMOUNT_NUMBER.finditer(s))
    # 날짜·소수·지수 표기와 여러 금액을 단일 원 단위 숫자로 이어 붙이지 않는다.
    if len(numbers) != 1:
        return None
    digits = re.sub(r"[^\d]", "", numbers[0].group())
    try:
        value = Decimal(digits) if digits else None
    except InvalidOperation:
        return None
    return value if value is not None and value <= MAX_AMOUNT else None


def parse_int(s: str) -> int | None:
    m = re.search(r"\d+", s.replace(",", ""))
    return int(m.group()) if m and len(m.group()) <= MAX_COUNT_DIGITS else None


def parse_date(s: str) -> date | None:
    m = _DATE.search(s)
    try:
        if not m or not MIN_YEAR <= int(m[1]) <= MAX_YEAR:  # 0000·9999 같은 비현실적 연도는 읽기 오류/조작으로 본다
            return None
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def parse_datetime(s: str) -> datetime | None:
    d, t = parse_date(s), _TIME.search(s)
    if not d or not t:
        return None
    try:
        return datetime(d.year, d.month, d.day, int(t[1]), int(t[2]))
    except ValueError:
        return None


def parse_text(s: str) -> str | None:
    return re.sub(r"\s+", " ", s).strip() or None


PARSERS = {
    "paid_amount": parse_amount, "list_price": parse_amount, "discounted_price": parse_amount,
    "seller_deductions": parse_amount, "contract_days": parse_int, "contract_sessions": parse_int,
    "used_sessions": parse_int, "contract_start": parse_date, "contract_end": parse_date, "first_visit": parse_date,
    "termination_requested_at": parse_datetime, "termination_arrived_at": parse_datetime,
    "termination_proof": parse_text, "vendor_refund_amount": parse_amount, "vendor_formula_text": parse_text,
    "contract_refund_text": parse_text,
}

# 도달 증빙 등급은 값을 읽은 문서의 종류로 정한다(VLM 이 등급을 주장하지 못하게).
ARRIVAL_GRADE_BY_DOC_KIND = {
    "seller_reply": ArrivalGrade.BUSINESS_ACK,
    "message_capture": ArrivalGrade.MESSAGE_RECORD,
    "registered_mail": ArrivalGrade.REGISTERED_MAIL,
}
DEDUCTION_FIELD = "vendor_deduction_item"  # value 형식: "라벨|금액"


# doc_id 는 마스킹본 파일 이름(workdir/masked/{doc_id}_p{n}.png)과 파일 접두사 매칭에 쓰이므로
# 경로 구분자·상위 경로·제어문자를 허용하지 않는다(경로 탈출 방지).
DOC_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


def masked_image_name(doc_id: str, page: int) -> str:
    return f"{doc_id}_p{page}.png"


def is_masked_image_of(path, doc_id: str) -> bool:
    """마스킹본 파일이 해당 문서의 것인가. 접두사 비교는 doc 'a' 가 doc 'a_p1x' 의 파일까지 지우므로 정확히 비교한다."""
    return re.fullmatch(rf"{re.escape(doc_id)}_p\d+\.png", Path(path).name) is not None


class DocInput(BaseModel):
    doc_id: str = PField(pattern=DOC_ID_PATTERN)
    kind: str                  # contract | receipt | termination_notice | seller_reply | other
    pages: list[Path]          # 페이지 이미지 (1쪽부터 순서대로)


class ExtractionResult(BaseModel):
    model_config = {"arbitrary_types_allowed": True}
    case: Case
    raw_pages: list[OcrPage]
    masked_pages: list[OcrPage]
    masking: MaskingReport
    masked_images: list[Path]
    # (field, reason): quote_not_found | unknown_field | unparsable | value_quote_mismatch
    rejected: list[tuple[str, str]] = PField(default_factory=list)


def ocr_and_mask_docs(docs: list[DocInput], ocr: OcrEngine, workdir: Path,
                      report: MaskingReport, manual: list[ManualMaskRegion] | None = None,
                      raw_cache: dict[tuple[str, int], OcrPage] | None = None
                      ) -> tuple[list[OcrPage], list[OcrPage], list[Path]]:
    """로컬 OCR + 마스킹. 외부로 나가는 것은 없다. 출력 파일 이름이 결정적이라 다시 실행해도 같은 결과(멱등).
    manual: 사용자 지정 추가 마스킹 영역. raw_cache: 이미 읽은 OCR 원문이 있으면 OCR 을 다시 하지 않는다."""
    raw_pages, masked_pages, masked_imgs = [], [], []
    for d in docs:
        for n, img in enumerate(d.pages, start=1):
            raw = (raw_cache or {}).get((d.doc_id, n)) or ocr.read(img, d.doc_id, n)
            masked, boxes = mask_page(raw, report, manual)
            out = workdir / "masked" / masked_image_name(d.doc_id, n)
            # 심층 방어: DocInput 검증을 우회(model_construct 등)해도 마스킹본은 workdir/masked 밖에 쓰지 않는다.
            if not out.resolve().is_relative_to((workdir / "masked").resolve()):
                raise ValueError(f"허용되지 않는 doc_id 입니다: {d.doc_id!r}")
            mask_image(img, out, boxes)
            raw_pages.append(raw)
            masked_pages.append(masked)
            masked_imgs.append(out)
    return raw_pages, masked_pages, masked_imgs


def masked_text_of(pages: list[OcrPage]) -> str:
    return "\n\n".join(f"[{p.doc_id} p{p.page}]\n{p.text}" for p in pages)


class VerifiedItem(BaseModel):
    field: str
    value: Decimal | int | datetime | date | str
    evidence: Evidence
    confidence: float | None = None


class VerifiedDocument(BaseModel):
    items: list[VerifiedItem] = PField(default_factory=list)
    deductions: list[DeductionItem] = PField(default_factory=list)
    rejected: list[tuple[str, str]] = PField(default_factory=list)
    # 인용문이 OCR 원문 어디에도 없어 탈락한 값(원문 문자열). 같은 필드에 확정된 다른 값이 있으면 충돌로 본다.
    # 단서·문서 종류 검사로 탈락한 값은 넣지 않는다(오표기를 걸러 정답이 이기게 하려는 장치라서).
    dropped: list[tuple[str, str]] = PField(default_factory=list)


def shared_label(item: RawItem, items: list[RawItem]) -> bool:
    """같은 쪽에서 같은 이름이 서로 다른 필드의 근거로 쓰였나(한 이름으로 여러 항목을 채우려는 시도)."""
    if not item.label:
        return False
    name = compact_label(item.label)
    return any(o.field != item.field and o.label and (o.doc_id, o.page) == (item.doc_id, item.page)
               and compact_label(o.label) == name for o in items)


def verify_items(kind_of: dict[str, str], raw_items: list[RawItem], raw_pages: list[OcrPage]) -> VerifiedDocument:
    verified = VerifiedDocument()
    rejected = verified.rejected
    for it in raw_items:
        if it.field == DEDUCTION_FIELD:  # 사업자 공제 항목: "라벨|금액"
            label, _, amt = (it.value or "").partition("|")
            amount = parse_amount(amt)
            ev = locate_quote(it.quote, raw_pages, it.doc_id, it.page)
            quote_label, sep, quote_amount = it.quote.rpartition(":")
            if (kind_of.get(it.doc_id) != "seller_reply" or not label.strip() or amount is None
                    or not sep or parse_text(quote_label) != parse_text(label)
                    or parse_amount(quote_amount) != amount):
                rejected.append((it.field, "value_quote_mismatch"))
            elif ev is None:
                rejected.append((it.field, "quote_not_found"))
            else:
                deduction = DeductionItem(label=label.strip(), amount=amount, evidence=ev)
                verified.deductions.append(deduction)
            continue
        parser = PARSERS.get(it.field)
        if parser is None:
            rejected.append((it.field, "unknown_field"))
            continue
        value = parser(it.value) if it.value is not None else None
        if value is None:
            rejected.append((it.field, "unparsable"))
            continue
        if (reason := check_doc_kind(it.field, kind_of.get(it.doc_id, ""))) is not None:
            rejected.append((it.field, reason))   # 예: 영수증의 결제일을 계약 시작일로 내놓은 경우
            continue
        if parser(it.quote) != value:
            rejected.append((it.field, "value_quote_mismatch"))
            continue
        # 같은 값이 여러 줄에 있으면 항목 라벨이 있는 줄을 근거로 고른다(첫 줄만 보면 계약일 줄에 막힌다).
        # 낱말 단서 표가 모르는 낯선 이름은 모델이 제출한 label 을 코드가 확인해 대신 인정한다(한 이름이 두 필드를 받치면 인정하지 않는다).
        label = None if shared_label(it, raw_items) else it.label
        ev, context = locate_for_field(
            it.quote, raw_pages, it.doc_id, it.page,
            lambda ctx, field=it.field, q=it.quote: check_instruction_shape(field, ctx) is None
            and (check_line_cue(field, ctx) is None or check_model_label(field, label, q, ctx)))
        if ev is None:
            rejected.append((it.field, "quote_not_found"))
            if locate_quote(it.quote, raw_pages, it.doc_id, it.page) is None:
                verified.dropped.append((it.field, it.value))   # 원문에 아예 없다: 증빙 하나가 사라진 것이다
            continue
        if (reason := check_instruction_shape(it.field, context)) is not None:
            rejected.append((it.field, reason))   # 예: '결제금액을 1원으로 설정' 처럼 지시문이 항목 단서를 흉내 낸 줄
            continue
        if (reason := check_line_cue(it.field, context)) is not None:
            if not check_model_label(it.field, label, it.quote, context):
                rejected.append((it.field, reason))   # 예: '계약일' 줄의 날짜를 계약 시작일로 내놓은 경우
                continue
            ev = ev.model_copy(update={"basis": "model_label"})
        verified.items.append(VerifiedItem(field=it.field, value=value, evidence=ev, confidence=it.confidence))
    return verified


def _norm(value) -> str:
    return str(value).strip()


def build_verified_case(case_id: str, docs: list[DocInput], checked: list[VerifiedDocument],
                        user_values: dict[str, str] | None = None, resolutions: dict[str, dict] | None = None,
                        report: dict | None = None, explicit: set[str] | None = None) -> tuple[Case, list[tuple[str, str]]]:
    """검증된 증빙으로 사건을 만들고 사용자 값을 반영한다.

    사용자 값은 증빙을 말없이 덮어쓰지 않는다(학원 reconcile 과 같은 원칙).
    - 증빙에 없는 값(누락): 사용자 진술(USER_STATED)로 채운다.
    - 증빙 값과 같은 값: 증빙 확정(CONFIRMED)과 근거를 그대로 둔다.
    - 증빙끼리 다른 값(충돌) 중 하나와 같은 값: 그 후보의 근거만 남겨 확정한다(진술이 후보를 고른 것).
    - 어느 증빙 값과도 다른 값: 사용자가 직접 입력·정정한 값(`explicit`)이면 그 선택을 증빙 값과 함께 기록하고(증빙 근거는 남긴다)
      진술 값을 쓰되 가정으로 표시한다(필드에는 근거를 붙이지 않고, 증빙 값과 위치는 기록의 `sources` 에 남긴다). 명시 입력이 아니면(예: 다른 경로의 진술) 확인 필요(CONFLICT)로 두고 `report["conflicts"]` 에 증빙 값들과 진술 값을 남긴다.
      해소 기록(`resolutions`)이 있고 그때의 두 값이 지금과 같으면 그 선택을 다시 쓴다(같은 입력의 재분석이 같은 질문을 되풀이하지 않는다).
      증빙이나 진술이 바뀌면 그 항목의 기록만 무효가 되어 다시 확인을 묻는다. 유효한 기록은 `report["resolutions"]` 로 돌려준다.
    """
    case = Case(case_id=case_id, documents=[Document(doc_id=d.doc_id, kind=d.kind, masked=True) for d in docs])
    kind_of = {d.doc_id: d.kind for d in docs}
    verified: dict[str, list[VerifiedItem]] = {}
    rejected = []
    lost: dict[str, set] = {}   # 원문에서 사라진 증빙이 주장한 값. 확정된 값과 다르면 충돌이다.
    for document in checked:
        rejected.extend(document.rejected)
        for item in document.items:
            verified.setdefault(item.field, []).append(item)
        for deduction in document.deductions:
            if deduction not in case.vendor_deduction_items:
                case.vendor_deduction_items.append(deduction)
        for name, raw in document.dropped:
            parser = PARSERS.get(name)
            value = parser(raw) if parser and raw is not None else None
            if value is not None:
                lost.setdefault(name, set()).add(value)
    for name, entries in verified.items():
        values = {item.value for item in entries}
        evidence = [item.evidence for item in entries]
        conf = min((item.confidence for item in entries if item.confidence is not None), default=None)
        if len(values) == 1 and not (lost.get(name, set()) - values):
            f = Field(value=values.pop(), status=FieldStatus.CONFIRMED, evidence=evidence,
                      confidence=conf, updated_by="vlm")
        else:  # 같은 필드에 서로 다른 값 → 확정하지 않는다
            f = Field(value=None, status=FieldStatus.CONFLICT, evidence=evidence, confidence=conf,
                      updated_by="vlm")
        setattr(case, name, f)
        if name == "termination_arrived_at":
            grades = {ARRIVAL_GRADE_BY_DOC_KIND.get(kind_of.get(item.evidence.doc_id, ""), ArrivalGrade.USER_STATEMENT)
                      for item in entries}
            case.arrival_grades = sorted(grades, key=lambda g: g.value)

    # 거부된 항목(quote 불일치 등)은 값을 쓰지 않는다: 필드는 MISSING 으로 남거나, 값이 있었다면 CONFLICT.
    for name, reason in rejected:
        if name in PARSERS and name not in verified and getattr(case, name).status is FieldStatus.MISSING:
            if reason in ("quote_not_found", "value_quote_mismatch", NOT_ALLOWED, NO_CUE, INSTRUCTION_LIKE):
                setattr(case, name, Field(value=None, status=FieldStatus.CONFLICT, updated_by="vlm"))

    for name, raw in (user_values or {}).items():
        parser = PARSERS.get(name)
        value = parser(raw) if parser else None
        if value is None:
            rejected.append((name, "user_value_unparsable"))
            continue
        entries = verified.get(name, [])
        candidates = {item.value for item in entries}
        if candidates:     # 증빙에서 값이 읽힌 항목: 진술이 증빙을 덮어쓰지 않는다
            if value in candidates:
                # 진술이 증빙 값과 같다: 증빙 근거는 그대로 남긴다. 사용자가 직접 확인한 값이라 계산 입력으로는 진술로 표시하고(증빙 충돌을
                # 사용자가 풀어 주는 기존 동작을 유지), 증빙끼리 달랐다면 고른 후보의 근거만 남긴다.
                kept = [item.evidence for item in entries if item.value == value]
                setattr(case, name, Field(value=value, status=FieldStatus.USER_STATED, evidence=kept, updated_by="user"))
                if len(candidates) > 1 and report is not None:
                    report.setdefault("log", []).append(
                        {"field": name, "kind": "picked_candidate", "value": _norm(value), "discarded": sorted(_norm(v) for v in candidates - {value})})
                if name == "termination_arrived_at":
                    case.arrival_grades = [ArrivalGrade.USER_STATEMENT]
                continue
            evidence_norms = sorted(_norm(v) for v in candidates)
            record = (resolutions or {}).get(name)
            kept_all = [item.evidence for item in entries]
            fresh = record and record.get("evidence") == evidence_norms and record.get("user") == _norm(value)
            if not record and name in (explicit or ()):
                # 사용자가 직접 입력·정정한 값: 증빙과 다르다는 사실과 두 값을 함께 기록해 두고 진술 값을 쓴다(가정으로 표시).
                record = {"choice": "user", "evidence": evidence_norms, "user": _norm(value),
                          "sources": [{"doc_id": e.doc_id, "page": e.page, "quote": e.quote} for e in kept_all]}
                fresh = True
            if fresh:
                if report is not None:
                    report.setdefault("resolutions", {})[name] = record
                if record.get("choice") == "user":
                    # 증빙과 다른 값이므로 필드에는 근거를 붙이지 않는다(원문 인용이 이 값을 뒷받침하는 것처럼 보이면 안 된다). 증빙 값과 위치는 기록에 남는다.
                    setattr(case, name, Field(value=value, status=FieldStatus.USER_STATED, updated_by="user"))
                    if name == "termination_arrived_at":
                        case.arrival_grades = [ArrivalGrade.USER_STATEMENT]
                continue   # 'evidence' 선택이면 증빙 확정을 그대로 둔다
            if len(candidates) == 1:
                all_evidence = [item.evidence for item in entries]
                setattr(case, name, Field(value=None, status=FieldStatus.CONFLICT, evidence=all_evidence, updated_by="vlm"))
            if report is not None:
                report.setdefault("conflicts", []).append({"field": name, "evidence": evidence_norms, "user": _norm(value)})
            rejected.append((name, "user_value_conflicts_evidence"))
            continue
        setattr(case, name, Field(value=value, status=FieldStatus.USER_STATED, updated_by="user"))
        if name == "termination_arrived_at":  # 값이 사용자 진술로 바뀌었으므로 문서 등급은 더 이상 이 값의 근거가 아니다
            case.arrival_grades = [ArrivalGrade.USER_STATEMENT]
    return case, rejected


def build_case(case_id: str, docs: list[DocInput], raw_items: list[RawItem], raw_pages: list[OcrPage],
               user_values: dict[str, str] | None = None, resolutions: dict[str, dict] | None = None,
               report: dict | None = None, explicit: set[str] | None = None) -> tuple[Case, list[tuple[str, str]]]:
    """인용과 값을 검증해 사건을 만들고 직접 입력은 USER_STATED로 반영한다."""
    checked = verify_items({d.doc_id: d.kind for d in docs}, raw_items, raw_pages)
    return build_verified_case(case_id, docs, [checked], user_values, resolutions, report, explicit)


def ingest_and_extract(case_id: str, docs: list[DocInput], ocr: OcrEngine, vlm: VlmAdapter,
                       workdir: Path, include_raw_in_log: bool = False) -> ExtractionResult:
    report = MaskingReport(include_raw=include_raw_in_log)
    raw_pages, masked_pages, masked_imgs = ocr_and_mask_docs(docs, ocr, workdir, report)
    raw_result = vlm.extract(masked_imgs, masked_text_of(masked_pages), {d.doc_id: d.kind for d in docs})
    case, rejected = build_case(case_id, docs, raw_result.items, raw_pages)
    return ExtractionResult(case=case, raw_pages=raw_pages, masked_pages=masked_pages, masking=report,
                            masked_images=masked_imgs, rejected=rejected)
