"""학원·교습소 화면용 사건 서비스(서버가 마스킹 승인 게이트를 쥔다).

흐름: 업로드(또는 가상 사건) → 로컬 OCR·마스킹 → 사용자가 마스킹본 승인(지문 일치) → 추출(가상 대역 또는 구독 CLI)
→ 코드 검증·계산(analyze_hagwon_case) → 버전 기록. 사용자 답변·보완 증빙은 새 버전으로 쌓인다.

원칙: 승인 전에는 어떤 모델 호출도 없다. 계산·검증은 코드만 한다. 법적 결론·승소 가능성·판례는 다루지 않는다.
헬스장 그래프와 섞지 않으며, 추출 지시문·엔진 모듈(hagwon_*)은 수정하지 않고 호출만 한다.
"""
import hashlib
import json
import shutil
import time
from base64 import b64encode
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError

from refundkeeper.api.uploads import UploadError, UploadStore
from refundkeeper.assistant.subscription_cli import CliFailure, SubscriptionCli
from refundkeeper.config import Settings
from refundkeeper.extract.hagwon_pipeline import verify_hagwon_items
from refundkeeper.extract.hagwon_prompts import build_request
from refundkeeper.extract.hagwon_facts import parse_hours
from refundkeeper.extract.legibility import is_unreadable, unreadable_message
from refundkeeper.extract.masking import MaskEvent, MaskingReport, masking_fingerprint
from refundkeeper.extract.ocr import OcrPage, get_default_ocr
from refundkeeper.extract.pipeline import (DocInput, is_masked_image_of, ocr_and_mask_docs, parse_amount, parse_date,
                                            parse_datetime)
from refundkeeper.extract.prompts import PageText
from refundkeeper.extract.subscription_vlm import ApprovedCliVlm
from refundkeeper.extract.vlm import GatedVlm, MaskingNotConfirmed, RawExtraction, RawItem
from refundkeeper.hagwon.demo_cases import SCENARIOS, demo_items, render_document
from refundkeeper.hagwon.reconcile import CHOICE_EVIDENCE, CHOICE_USER, make_resolution
from refundkeeper.hagwon.service import DISCLAIMER, SCOPE_NOTICE, HagwonReport, analyze_hagwon_case
from refundkeeper.schemas.hagwon import HagwonReason

MAX_DOCS, MAX_PAGES = 12, 20            # 구독 CLI 이미지 한도(20장)와 맞춘다
MAX_VALUE_LENGTH = 60
CASE_TTL_SECONDS = 24 * 3600      # 사건 보관 시간(마스킹본·진술 포함). 지난 사건은 서버 시작·새 사건 생성 때 지운다
MAX_ACTIVE_CASES = 30
MAX_MANUAL_REGIONS = 30    # 문서당 직접 가리기 영역 상한
USER_FIELDS = {"provider_type", "lesson_mode", "return_reason", "period_within_one_month"}
ANSWER_FIELDS = {"provider_type", "return_reason", "period_within_one_month", "paid_amount", "course_start", "course_end",
                 "total_lesson_hours", "elapsed_lesson_hours", "termination_requested_at", "unable_from"}
FAILURE_MESSAGES = {
    "subscription_required": "구독 CLI에 로그인되어 있지 않아요. 로그인한 뒤 다시 시도해 주세요.",
    "model_unavailable": "설정된 모델을 지금 쓸 수 없어요. 잠시 뒤 다시 시도해 주세요.",
    "image_limit": "올린 쪽수가 너무 많아 한 번에 읽을 수 없어요. 문서를 줄여 다시 올려 주세요.",
    "invalid_response": "모델 응답을 읽을 수 없었어요. 다시 시도해 주세요. 계산은 시작하지 않았어요.",
}


class WebError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class DocState(BaseModel):
    doc_id: str
    kind: str
    pages: int


class VersionEntry(BaseModel):
    version: int
    trigger: str
    created_at: str
    engine: str
    seller_amount: int | None = None
    doc_ids: list[str] = Field(default_factory=list)
    report: dict


class CaseState(BaseModel):
    case_id: str
    scenario: str                              # upload | 가상 사건 이름
    user: dict
    docs: list[DocState] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)      # 마스킹 승인을 기다리는 문서
    approvals: dict[str, str] = Field(default_factory=dict)
    masked_pages: list[OcrPage] = Field(default_factory=list)
    masking: MaskingReport = Field(default_factory=MaskingReport)
    raw_items: list[RawItem] = Field(default_factory=list)
    user_values: dict[str, str] = Field(default_factory=dict)
    resolutions: dict[str, dict] = Field(default_factory=dict)   # 충돌 해소 기록(선택 당시의 두 값 포함)
    seller_amount: int | None = None
    supplement_done: bool = False
    versions: list[VersionEntry] = Field(default_factory=list)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _won(value) -> str:
    return f"{int(Decimal(str(value))):,}원"


def _validate_answer(key: str, value: str) -> None:
    """사용자가 알려 주는 값의 형식을 저장·계산 전에 확인한다(줄바꿈·제어문자 거부, 날짜·금액·시간 형식)."""
    if any(ord(ch) < 32 for ch in value):
        raise WebError(422, "줄바꿈이나 특수 문자는 입력할 수 없어요.")
    if key == "paid_amount" and (parse_amount(value) or 0) <= 0:
        raise WebError(422, "납부한 교습비는 0보다 큰 금액으로 입력해 주세요. (예: 372000)")
    if key in {"course_start", "course_end"} and parse_date(value) is None:
        raise WebError(422, "날짜는 2026-01-18 형식으로 입력해 주세요.")
    if key in {"termination_requested_at", "unable_from"} and parse_datetime(value) is None and parse_date(value) is None:
        raise WebError(422, "날짜와 시간은 2026-01-26 13:25 형식으로 입력해 주세요.")
    if key in {"total_lesson_hours", "elapsed_lesson_hours"}:
        hours = parse_hours(value)
        if hours is None or hours > 10_000 or (key == "total_lesson_hours" and hours <= 0):
            raise WebError(422, "교습시간은 숫자로 입력해 주세요. 총 교습시간은 0보다 커야 해요. (예: 20)")


class HagwonWebService:
    def __init__(self, directory: Path, uploads: UploadStore, cli: SubscriptionCli, settings: Settings):
        self.base = directory / "hagwon"
        self.uploads, self.cli, self.settings = uploads, cli, settings
        self.lock = RLock()          # 사건 생성·삭제·정리처럼 저장소 전체에 걸린 일
        self._case_locks: dict[str, RLock] = {}
        self._ocr = None
        self.purge_stale()

    def case_lock(self, case_id: UUID | str) -> RLock:
        """사건별 락. 구독 CLI 를 기다리는 동안 다른 사건의 조회·답변이 막히지 않게 한다."""
        with self.lock:
            return self._case_locks.setdefault(str(case_id), RLock())

    def purge_stale(self) -> int:
        """보관 시간이 지난 사건 폴더를 지운다. 남은 활성 사건 수를 세기 위해 새 사건 전에도 부른다."""
        removed, cutoff = 0, time.time() - CASE_TTL_SECONDS
        if self.base.is_dir():
            for child in self.base.iterdir():
                state = child / "state.json"
                touched = (state if state.exists() else child).stat().st_mtime
                if child.is_dir() and touched < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
        return removed

    def _require_capacity(self) -> None:
        self.purge_stale()
        if self.base.is_dir() and sum(1 for c in self.base.iterdir() if c.is_dir()) >= MAX_ACTIVE_CASES:
            raise WebError(409, "진행 중인 사건이 너무 많아요. 쓰지 않는 사건을 지운 뒤 다시 시작해 주세요.")

    # ------------------------------------------------------------------ 저장소
    def _dir(self, case_id: UUID | str) -> Path:
        return self.base / str(UUID(str(case_id)))

    def _save(self, state: CaseState) -> None:
        folder = self._dir(state.case_id)
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / "state.json.tmp"
        temp.write_text(state.model_dump_json(), encoding="utf-8")
        temp.replace(folder / "state.json")

    def _load(self, case_id: UUID) -> CaseState:
        path = self._dir(case_id) / "state.json"
        if not path.is_file():
            raise WebError(404, "사건을 찾을 수 없어요.")
        return CaseState.model_validate_json(path.read_text(encoding="utf-8"))

    def delete(self, case_id: UUID) -> bool:
        with self.lock:
            existed = self._dir(case_id).is_dir()
            self.uploads.delete_for_case(str(case_id))
            if existed:
                shutil.rmtree(self._dir(case_id))
            return existed

    # ------------------------------------------------------------------ 지문·승인
    def _image_paths(self, state: CaseState, doc_id: str) -> list[Path]:
        folder = self._dir(state.case_id) / "masked"
        return sorted((p for p in folder.glob("*.png") if is_masked_image_of(p, doc_id)),
                      key=lambda p: int(p.stem.rsplit("_p", 1)[1]))

    def _fingerprint(self, state: CaseState, doc_id: str) -> str:
        """마스킹 결과 지문에 사용자가 본 PNG 내용까지 묶는다. 승인 뒤 이미지나 텍스트가 바뀌면 달라진다."""
        digest = hashlib.sha256(masking_fingerprint(doc_id, state.masked_pages, state.masking).encode())
        for path in self._image_paths(state, doc_id):
            digest.update(path.name.encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()[:32]

    # ------------------------------------------------------------------ 사건 시작
    def start_upload(self, upload_id: str, user: dict) -> dict:
        with self.lock:
            self._require_capacity()
            case_id = uuid4()
            try:
                docs = self.uploads.claim(upload_id, str(case_id))
            except UploadError as error:
                raise WebError(error.status, str(error)) from error
            state = CaseState(case_id=str(case_id), scenario="upload", user=self._clean_user(user))
            try:
                self._ingest(state, docs)
            except WebError:
                self.delete(case_id)
                raise
            self._save(state)
            self._discard_originals(case_id)
            return self.view(case_id)

    def start_demo(self, key: str) -> dict:
        scenario = SCENARIOS.get(key)
        if scenario is None:
            raise WebError(404, "알 수 없는 가상 사건이에요.")
        from demo.synth_evidence import FontNotFound, find_font
        with self.lock:
            self._require_capacity()
            case_id = uuid4()
            state = CaseState(case_id=str(case_id), scenario=key, user=dict(scenario.user), seller_amount=scenario.seller_amount)
            try:
                self._render_demo(state, scenario.docs, find_font())
            except FontNotFound as error:
                raise WebError(409, "가상 증빙 이미지를 그리는 한글 폰트를 찾지 못했어요. DEMO_FONT 환경변수에 .ttf 경로를 지정해 주세요.") from error
            self._save(state)
            return self.view(case_id)

    def _render_demo(self, state: CaseState, docs, font_path: str) -> None:
        folder = self._dir(state.case_id)
        shutil.rmtree(folder / "source", ignore_errors=True)
        report = state.masking
        from refundkeeper.extract.masking import mask_image, mask_page
        for doc in docs:
            for number in range(1, len(doc.pages) + 1):
                source, page = render_document(doc, number, folder / "source", font_path)
                masked, boxes = mask_page(page, report)
                mask_image(source, folder / "masked" / f"{doc.doc_id}_p{number}.png", boxes)
                state.masked_pages.append(masked)
            state.docs.append(DocState(doc_id=doc.doc_id, kind=doc.kind, pages=len(doc.pages)))
            state.pending.append(doc.doc_id)
        self._scrub_event_hashes(state)
        shutil.rmtree(folder / "source", ignore_errors=True)

    @staticmethod
    def _scrub_event_hashes(state: CaseState) -> None:
        """마스킹 이벤트의 원문 해시를 지운다. 전화번호·계좌처럼 경우의 수가 작은 값은 해시 앞 12자리만으로도
        무차별 대입으로 복원할 수 있어 state.json 에 남기지 않는다. 지문은 마스킹본 텍스트·종류·길이·위치와 PNG 해시로 계속 묶인다."""
        for event in state.masking.events:
            event.original_sha256_12 = "redacted"

    def _clean_user(self, user: dict) -> dict:
        return {k: v for k, v in user.items() if k in USER_FIELDS and v is not None}

    def _ingest(self, state: CaseState, docs: list[DocInput]) -> None:
        if len(state.docs) + len(docs) > MAX_DOCS or sum(d.pages for d in state.docs) + sum(len(d.pages) for d in docs) > MAX_PAGES:
            raise WebError(409, f"한 사건에는 문서 {MAX_DOCS}개, {MAX_PAGES}쪽까지만 올릴 수 있어요.")
        known = {d.doc_id for d in state.docs}
        if any(d.doc_id in known for d in docs):
            raise WebError(409, "이미 올린 문서예요.")
        try:
            if self._ocr is None:
                self._ocr = get_default_ocr()
            raw, masked, _images = ocr_and_mask_docs(docs, self._ocr, self._dir(state.case_id), state.masking)
        except WebError:
            raise
        except Exception as error:   # OCR 엔진 부재·이미지 오류 등: 내부 예외 문구는 사용자에게 보이지 않는다
            raise WebError(503, "문서를 읽는 OCR을 사용할 수 없어요. 한국어 OCR 설정을 확인한 뒤 다시 시도해 주세요.") from error
        del raw   # 마스킹 전 OCR 원문은 보관하지 않는다
        from refundkeeper.extract.industry_guess import outside_scope
        if outside_scope(masked):
            raise WebError(409, "지원하지 않는 체육시설의 단서가 있어요. 학원·교습소 자료를 확인해 주세요.")
        state.masked_pages.extend(masked)
        self._scrub_event_hashes(state)
        for doc in docs:
            state.docs.append(DocState(doc_id=doc.doc_id, kind=doc.kind, pages=len(doc.pages)))
            state.pending.append(doc.doc_id)

    def _discard_originals(self, case_id: UUID) -> None:
        self.uploads.delete_for_case(str(case_id))

    # ------------------------------------------------------------------ 보완 증빙
    def add_evidence(self, case_id: UUID, upload_id: str) -> dict:
        with self.case_lock(case_id):
            state = self._load(case_id)
            if state.pending:
                raise WebError(409, "먼저 지금 확인 중인 문서의 마스킹을 승인해 주세요.")
            try:
                docs = self.uploads.claim(upload_id, str(case_id))
            except UploadError as error:
                raise WebError(error.status, str(error)) from error
            docs = [d.model_copy(update={"doc_id": f"{upload_id}_{d.doc_id}"}) for d in docs]
            try:
                self._ingest(state, docs)
            except WebError:
                self.uploads.delete(upload_id, for_case=True)
                raise
            self._save(state)
            self._discard_originals(case_id)
            return self.view(case_id)

    def add_demo_evidence(self, case_id: UUID) -> dict:
        with self.case_lock(case_id):
            state = self._load(case_id)
            scenario = SCENARIOS.get(state.scenario)
            if scenario is None or not scenario.supplement_docs or state.supplement_done:
                raise WebError(409, "이 사건에는 추가할 가상 보완 증빙이 없어요.")
            if state.pending:
                raise WebError(409, "먼저 지금 확인 중인 문서의 마스킹을 승인해 주세요.")
            from demo.synth_evidence import FontNotFound, find_font
            try:
                self._render_demo(state, scenario.supplement_docs, find_font())
            except FontNotFound as error:
                raise WebError(409, "가상 증빙 이미지를 그리는 한글 폰트를 찾지 못했어요.") from error
            state.supplement_done = True
            self._save(state)
            return self.view(case_id)

    # ------------------------------------------------------------------ 승인·추출
    def approve(self, case_id: UUID, fingerprints: dict[str, str], mode: str, consent: bool) -> dict:
        with self.case_lock(case_id):
            state = self._load(case_id)
            if not state.pending:
                raise WebError(409, "승인할 문서가 없어요.")
            expected = {d: self._fingerprint(state, d) for d in state.pending}
            if fingerprints != expected:
                raise WebError(409, "마스킹된 문서가 바뀌었거나 확인하지 않은 문서가 있어요. 화면을 새로 고쳐 다시 확인해 주세요.")
            approvals = {**state.approvals, **expected}
            if mode == "demo":
                if state.scenario == "upload":
                    raise WebError(409, "올린 자료는 가상 대역으로 읽을 수 없어요. 구독 CLI 자동 추출을 선택해 주세요.")
                items, engine = self._demo_extract(state), "가상 대역(모델 호출 없음)"
            elif mode == "cli_auto":
                if not consent:
                    raise WebError(409, "마스킹된 증빙을 구독 CLI로 보내는 데 동의해 주세요.")
                if state.scenario != "upload":
                    raise WebError(409, "가상 사건은 모델을 부르지 않고 가상 대역으로 진행해요.")
                items, engine = self._cli_extract(state, approvals)
            else:
                raise WebError(422, "알 수 없는 추출 방식이에요.")
            state.approvals = approvals
            trigger = "첫 분석" if not state.versions else "보완 증빙 추가"
            state.raw_items, state.pending = items, []
            self._record(state, trigger, engine)
            self._save(state)
            return self.view(case_id)

    def _demo_extract(self, state: CaseState) -> list[RawItem]:
        scenario = SCENARIOS[state.scenario]
        return demo_items(scenario, state.supplement_done)

    def _cli_extract(self, state: CaseState, approvals: dict[str, str]) -> tuple[list[RawItem], str]:
        from refundkeeper.graph.nodes import CLI_EXTRACTION_ERRORS
        routes = self.cli.available("extract")
        if not routes:
            raise WebError(409, "자동 추출에 연결된 구독 CLI와 설정된 1차 모델을 확인해 주세요.")
        kinds = {d.doc_id: d.kind for d in state.docs}
        expected = {d: self._fingerprint(state, d) for d in kinds}
        paths: dict[Path, bytes] = {}
        pages: list[PageText] = []
        for doc in state.docs:
            for page in sorted((p for p in state.masked_pages if p.doc_id == doc.doc_id), key=lambda p: p.page):
                path = self._dir(state.case_id) / "masked" / f"{doc.doc_id}_p{page.page}.png"
                paths[path] = path.read_bytes()
                pages.append(PageText(doc.doc_id, doc.kind, page.page, path.name, page.text))
        route = routes[0]
        adapter = ApprovedCliVlm(self.cli, route, paths)
        try:
            result: RawExtraction = GatedVlm(adapter).extract(list(paths), build_request(pages), kinds,
                                                              approvals=approvals, expected=expected)
        except MaskingNotConfirmed as error:
            raise WebError(409, "마스킹 확인을 다시 진행해 주세요.") from error
        except CliFailure as failure:
            reason = CLI_EXTRACTION_ERRORS.get(failure.code) or FAILURE_MESSAGES.get(failure.code, "호출에 실패했어요.")
            raise WebError(502, f"구독 CLI 추출을 마치지 못했어요. {reason} 마스킹 승인은 유지되니 다시 시도할 수 있어요.") from failure
        items = [i for i in result.items if i.doc_id in kinds]
        return items, f"구독 CLI · {route.provider} {route.model}"

    # ------------------------------------------------------------------ 사용자 답변
    def answer(self, case_id: UUID, values: dict[str, str], seller_amount: int | None, resolutions: dict[str, str] | None = None) -> dict:
        with self.case_lock(case_id):
            state = self._load(case_id)
            if state.pending or not state.versions:
                raise WebError(409, "마스킹 승인과 첫 분석을 마친 뒤에 답할 수 있어요.")
            clean = {k: str(v).strip() for k, v in values.items() if k in ANSWER_FIELDS and str(v).strip()}
            if any(len(v) > MAX_VALUE_LENGTH for v in clean.values()):
                raise WebError(422, "입력한 값이 너무 길어요.")
            for key, value in clean.items():
                _validate_answer(key, value)
            resolutions = {k.removeprefix("resolve:"): v for k, v in (resolutions or {}).items()}
            if any(v not in (CHOICE_EVIDENCE, CHOICE_USER) for v in resolutions.values()):
                raise WebError(422, "증빙 값과 직접 알려 준 값 중 하나를 골라 주세요.")
            if not clean and seller_amount is None and not resolutions:
                raise WebError(422, "알려 줄 값이 없어요.")
            answered = bool(clean)
            if clean.get("return_reason", HagwonReason.LEARNER_WITHDRAWAL.value) not in {r.value for r in HagwonReason}:
                raise WebError(422, "알 수 없는 환불 사유예요.")
            if clean.get("provider_type", "academy") not in {"academy", "gyosupso"}:
                raise WebError(422, "알 수 없는 시설 구분이에요.")
            if "period_within_one_month" in clean and clean["period_within_one_month"] not in {"true", "false"}:
                raise WebError(422, "예·아니요로 답해 주세요.")
            for key in ("provider_type", "return_reason"):   # 사용자 진술 필드: 증빙 값이 아니라 user 사실로 들어간다
                if key in clean:
                    state.user[key] = clean.pop(key)
            if "period_within_one_month" in clean:
                state.user["period_within_one_month"] = clean.pop("period_within_one_month") == "true"
            state.user_values = {**state.user_values, **clean}
            if seller_amount is not None:
                state.seller_amount = seller_amount
            trigger = "사용자 답변" if answered else "사업자 안내 금액 입력"
            if resolutions:
                trigger = self._apply_resolutions(state, resolutions, trigger)
            self._record(state, trigger, state.versions[-1].engine)
            self._save(state)
            return self.view(case_id)

    def _apply_resolutions(self, state: CaseState, resolutions: dict[str, str], trigger: str) -> str:
        """사용자가 고른 쪽을 기록한다. 지금 실제로 충돌 중인 항목만 받고, 선택 당시의 두 값을 함께 저장해 증빙이 바뀌면 무효로 만든다."""
        report, _ = self._analyze(state)
        open_conflicts = {c["field"]: c for c in report.value_conflicts}
        notes = []
        for name, choice in resolutions.items():
            conflict = open_conflicts.get(name)
            if conflict is None:
                raise WebError(409, "지금은 고를 필요가 없는 항목이에요. 화면을 새로 고쳐 주세요.")
            state.resolutions[name] = make_resolution(name, choice, conflict["evidence_value"], conflict["user_value"])
            chosen = conflict["user_display"] if choice == CHOICE_USER else conflict["evidence_display"]
            notes.append(f"{conflict['label']}: 증빙 {conflict['evidence_display']} · 진술 {conflict['user_display']} → "
                         f"{'사용자 진술' if choice == CHOICE_USER else '증빙 값'} {chosen} 선택")
        return f"{trigger} · 충돌 해소({'; '.join(notes)})"

    def page_image(self, case_id: UUID, doc_id: str, page: int) -> bytes:
        """근거를 확인하라고 보여 주는 가려진 쪽 이미지(원본이 아니다). 사건에 올린 문서의 쪽만 준다."""
        state = self._load(case_id)
        if doc_id not in {d.doc_id for d in state.docs} or not any(p.doc_id == doc_id and p.page == page for p in state.masked_pages):
            raise WebError(404, "찾을 수 없는 쪽이에요.")
        path = self._dir(state.case_id) / "masked" / f"{doc_id}_p{page}.png"
        if not path.is_file():
            raise WebError(404, "찾을 수 없는 쪽이에요.")
        return path.read_bytes()

    def add_manual_mask(self, case_id: UUID, doc_id: str, page: int, bbox: list[float]) -> dict:
        """사용자가 직접 고른 영역을 이미 가려진 이미지 위에 덧칠하고, 그 영역에 걸린 OCR 단어를 지운다.
        마스킹 이벤트(영역 좌표)와 PNG 가 바뀌므로 승인 지문이 달라져 이전 확인은 무효가 된다. 승인 전(마스킹 확인 중)에만 가능하다."""
        from PIL import Image, ImageDraw
        with self.case_lock(case_id):
            state = self._load(case_id)
            if doc_id not in state.pending:
                raise WebError(409, "마스킹을 확인하는 중인 문서에만 직접 가릴 수 있어요.")
            target = next((p for p in state.masked_pages if p.doc_id == doc_id and p.page == page), None)
            path = self._dir(state.case_id) / "masked" / f"{doc_id}_p{page}.png"
            if target is None or not path.is_file():
                raise WebError(404, "문서에 없는 쪽이에요.")
            x0, y0, x1, y1 = (float(v) for v in bbox)
            x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            if not all(v == v and abs(v) < 1e7 for v in (x0, y0, x1, y1)) or x0 < 0 or y0 < 0 or x1 > target.width or y1 > target.height:
                raise WebError(422, "가릴 영역이 이미지 밖에 있어요.")
            if x1 - x0 < 3 or y1 - y0 < 3:
                raise WebError(422, "가릴 영역이 너무 작아요. 조금 더 크게 골라 주세요.")
            if sum(1 for e in state.masking.events if e.doc_id == doc_id and e.kind == "manual") >= MAX_MANUAL_REGIONS:
                raise WebError(409, f"문서당 직접 가리기는 {MAX_MANUAL_REGIONS}개까지 가능해요.")
            region = (x0, y0, x1, y1)
            overlaps = lambda b: b[0] < x1 and x0 < b[2] and b[1] < y1 and y0 < b[3]   # noqa: E731
            removed = [w for w in target.words if overlaps(w.bbox)]
            index = state.masked_pages.index(target)
            pages = [target, *target.alt_pages]
            for number, item in enumerate(pages):
                item_words = [w for w in item.words if not overlaps(w.bbox)]
                pages[number] = item.model_copy(update={"words": item_words, "alt_pages": []})
            state.masked_pages[index] = pages[0].model_copy(update={"alt_pages": pages[1:]})
            with Image.open(path) as img:
                canvas = img.convert("RGB")
            ImageDraw.Draw(canvas).rectangle(region, fill=(0, 0, 0))
            canvas.save(path, format="PNG")
            state.masking.events.append(MaskEvent(doc_id=doc_id, page=page, kind="manual", length=sum(len(w.text) for w in removed),
                                                  original_sha256_12="redacted", bboxes=[region]))
            self._save(state)
            return self.view(case_id)

    # ------------------------------------------------------------------ 분석·보기
    def _analyze(self, state: CaseState):
        kinds = {d.doc_id: d.kind for d in state.docs}
        approved = [p for p in state.masked_pages if p.doc_id in state.approvals]
        items = [i for i in state.raw_items if i.doc_id in state.approvals]
        report = analyze_hagwon_case(self.settings, dict(state.user), kinds, items, approved, state.user_values, state.resolutions)
        verified = verify_hagwon_items(kinds, items, approved)
        return report, verified

    def _record(self, state: CaseState, trigger: str, engine: str) -> None:
        try:
            report, verified = self._analyze(state)
        except ValidationError as error:   # 입력 조합을 계산기가 받지 못하는 경우(내부 문구는 숨긴다). 저장 전이라 사건은 그대로다.
            raise WebError(422, "입력한 값으로는 계산할 수 없어요. 날짜와 금액, 시간을 다시 확인해 주세요.") from error
        data = report_to_dict(report, verified, state)
        state.versions.append(VersionEntry(version=len(state.versions) + 1, trigger=trigger, created_at=_now(), engine=engine,
                                           seller_amount=state.seller_amount, doc_ids=[d.doc_id for d in state.docs], report=data))

    def view(self, case_id: UUID, version: int | None = None) -> dict:
        state = self._load(case_id)   # state.json 은 원자적으로 교체되므로 읽기는 락 없이 안전하다
        shown = None
        if state.versions:
            if version is None:
                shown = state.versions[-1]
            else:
                shown = next((v for v in state.versions if v.version == version), None)
                if shown is None:
                    raise WebError(404, "저장된 결과 버전을 찾을 수 없어요.")
        scenario = SCENARIOS.get(state.scenario)
        return {
            "case_id": state.case_id, "scenario": state.scenario,
            "status": "masking_review" if state.pending else "analyzed",
            "masking": self._review_docs(state) if state.pending else [],
            "report": shown.report if shown else None,
            "engine": shown.engine if shown else "",
            "versions": [{"version": v.version, "trigger": v.trigger, "created_at": v.created_at, "decision": v.report["decision"],
                          "amount": v.report.get("amount")} for v in state.versions],
            "shown_version": shown.version if shown else None,
            "can_add_evidence": not state.pending and bool(state.versions),
            "demo_supplement": bool(scenario and scenario.supplement_docs and not state.supplement_done and not state.pending),
            "notices": [SCOPE_NOTICE, DISCLAIMER], "retention_notice": RETENTION_NOTICE,
        }

    def _review_docs(self, state: CaseState) -> list[dict]:
        docs = []
        for doc_id in state.pending:
            pages = sorted((p for p in state.masked_pages if p.doc_id == doc_id), key=lambda p: p.page)
            kind = next(d.kind for d in state.docs if d.doc_id == doc_id)
            unreadable = [p.page for p in pages if is_unreadable(p.text)]
            counts: dict[str, int] = {}
            for event in state.masking.events:
                if event.doc_id == doc_id:
                    counts[event.kind] = counts.get(event.kind, 0) + 1
            docs.append({
                "doc_id": doc_id, "kind": kind, "fingerprint": self._fingerprint(state, doc_id), "masking_summary": counts,
                "unreadable_pages": unreadable, "unreadable_notice": unreadable_message(unreadable) if unreadable else "",
                "pages": [{"page": p.page, "text": p.text, "width": p.width, "height": p.height,
                           "image_base64": b64encode((self._dir(state.case_id) / "masked" / f"{doc_id}_p{p.page}.png").read_bytes()).decode("ascii")}
                          for p in pages]})
        return docs


RETENTION_NOTICE = ("가려진 이미지와 읽은 값은 이 PC에만 저장돼요. 원본 이미지는 가린 뒤 바로 지워요. "
                    "마지막 사용 후 24시간이 지나면 새 사건을 만들거나 서버를 켤 때 사건 전체가 지워지고, 화면의 '이 사건 기록 모두 삭제'로 바로 지울 수도 있어요. "
                    "구독 CLI로 읽기를 승인하면 가려진 이미지가 그 서비스로 전송되고, 그쪽 보관은 각 서비스의 약관을 따라요.")


def followups(report: HagwonReport, comparison: dict | None) -> list[dict]:
    """증빙·결과에서 바로 이어지는 후속 질문과 답(템플릿·코드 생성, 모델 호출 없음). 법적 결론·승소 가능성은 쓰지 않는다."""
    out: list[dict] = []
    if report.decision == "COMPLETE" and report.result is not None:
        out.append({"question": "이 금액은 어떻게 계산됐나요?",
                    "answer": f"{report.result.formula} 계산에 쓴 값과 출처는 '계산에 쓴 값과 출처'에 있어요. 금액은 코드가 계산했고 AI가 정한 값이 아니에요."})
        out.append({"question": "증빙을 더 내면 금액이 달라지나요?",
                    "answer": "납부액·총 교습시간·이미 수강한 교습시간이 달라지면 금액도 달라져요. 새 증빙이 지금 쓴 값과 다르면 어느 쪽이 맞는지 다시 물어요."})
        if comparison and comparison["direction"] != "same":
            out.append({"question": "학원이 안내한 금액과 왜 다른가요?",
                        "answer": f"학원 안내 {_won(comparison['seller_amount'])}과 계산값 {_won(comparison['computed_amount'])}의 차이는 "
                                  f"{_won(abs(Decimal(comparison['gap'])))}이에요. 차이의 이유는 이 도구가 알 수 없어요. "
                                  "학원에 산정 근거(경과 교습시간 기준·공제 항목)를 서면으로 물어보는 요청문 초안을 써 보세요."})
        out.append({"question": "언제까지 돌려받아야 하나요?",
                    "answer": "학원법 시행령 제18조제3항은 반환사유 발생일부터 5일 이내 반환하도록 정하고 있어요(조문 원문을 확인한 뒤 사용하세요)."})
    elif report.decision == "HOLD":
        out.append({"question": "왜 금액이 나오지 않나요?",
                    "answer": " ".join(report.messages[:2]) or "증빙이 부족하거나 값이 서로 달라 금액을 확정하지 않았어요. 아래 '확인이 필요해요'를 먼저 채워 주세요."})
        out.append({"question": "무엇을 더 내면 되나요?", "answer": "'필요한 증빙' 목록과 '확인이 필요해요' 질문을 보세요. 증빙을 추가하면 새 버전으로 다시 계산해요."})
    else:
        out.append({"question": "왜 금액을 계산하지 않았나요?", "answer": SCOPE_NOTICE})
        out.append({"question": "어디에 물어볼 수 있나요?", "answer": "한국소비자원 1372 소비자상담에서 상담받을 수 있어요. 아래 '1372 상담용 요약'을 가져가 보세요."})
    out.append({"question": "이 결과를 법적 판단으로 볼 수 있나요?", "answer": DISCLAIMER})
    return out


# ---------------------------------------------------------------------- 보고서 직렬화(순수 함수: 코드만)
KIND_LABEL = {"contract": "수강신청서·계약서", "receipt": "영수증·결제내역", "termination_notice": "환불 요청 기록",
              "seller_reply": "학원 답변", "message_capture": "문자·채팅 캡처", "other": "출석부·시간표 등"}
REJECT_MESSAGES = {   # 내부 사유 코드는 화면에 그대로 보이지 않는다
    "unknown_field": "알 수 없는 항목이라 쓰지 않았어요.", "unparsable": "값을 숫자·날짜로 읽을 수 없어 쓰지 않았어요.",
    "field_not_allowed_for_doc_kind": "이 문서에서는 읽지 않는 항목이라 쓰지 않았어요.",
    "value_quote_mismatch": "읽은 값이 증빙 원문과 맞지 않아 쓰지 않았어요.", "quote_not_found": "증빙 원문에서 해당 문구를 찾지 못해 쓰지 않았어요.",
    "quote_context_reads_as_instruction": "문서 속 문장이 지시문처럼 읽혀 값으로 쓰지 않았어요.",
    "quote_context_lacks_field_cue": "주변 문구가 해당 항목을 가리키지 않아 쓰지 않았어요.",
    "elapsed_basis_unclear": "경과 교습시간이 출석부 기준인지 시간표 기준인지 알 수 없어 쓰지 않았어요.",
}
FIELD_LABEL = {"provider_type": "시설 구분", "lesson_mode": "교습 방식", "course_start": "교습 시작일", "course_end": "교습 종료일",
               "total_lesson_hours": "총 교습시간", "paid_amount": "납부한 교습비", "elapsed_lesson_hours": "경과 교습시간",
               "termination_requested_at": "환불 요청 일시", "period_within_one_month": "교습기간 1개월 이내 여부",
               "return_reason": "환불 사유", "unable_from": "교습 불가 시작일"}


def seller_comparison(report: HagwonReport, seller_amount: int | None) -> dict | None:
    """코드가 계산한 금액과 사업자 안내 금액의 차이. 확정 금액이 없으면 비교하지 않는다."""
    if seller_amount is None or report.decision != "COMPLETE" or report.result is None or report.result.amount_rounded is None:
        return None
    computed = Decimal(report.result.amount_rounded)
    gap = computed - Decimal(seller_amount)
    return {"seller_amount": str(seller_amount), "computed_amount": str(computed), "gap": str(gap),
            "direction": "same" if gap == 0 else ("seller_lower" if gap > 0 else "seller_higher")}


def counseling_summary(report: HagwonReport, state: CaseState, evidence: list[dict], comparison: dict | None) -> str:
    """1372 상담용 요약(템플릿·코드 생성). 법적 결론·승소 가능성은 쓰지 않는다."""
    lines = ["[환불 상담용 사건 요약 — 환불지기가 증빙에서 읽은 내용입니다]", ""]
    reason = state.user.get("return_reason")
    lines.append(f"- 환불 사유(본인 진술): {'본인 사정으로 수강 포기' if reason == 'learner_withdrawal' else '학원이 교습을 제공하지 못함' if reason == 'provider_unable' else '미확인'}")
    for item in evidence:
        lines.append(f"- {FIELD_LABEL.get(item['field'], item['field'])}: {item['value']} ({KIND_LABEL.get(item['kind'], item['kind'])} {item['page']}쪽)")
    for row in report.sources:
        if not row["source"].startswith("증빙에서 확인"):
            lines.append(f"- {row['label']}: {row['value']} ({row['source']})")
    for conflict in report.value_conflicts:
        lines.append(f"- {conflict['label']}: 증빙 {conflict['evidence_display']} / 사용자 진술 {conflict['user_display']} (서로 달라 확인 중)")
    for note in report.reconcile_log:
        lines.append(f"- {note}")
    lines.append("")
    if report.decision == "COMPLETE" and report.result is not None:
        lines.append(f"- 별표 4 기준으로 코드가 계산한 반환 금액: {_won(report.result.amount_rounded)}")
        lines.append(f"- 계산식: {report.result.formula}")
        if comparison:
            lines.append(f"- 학원이 안내한 금액: {_won(comparison['seller_amount'])} (차이 {_won(abs(Decimal(comparison['gap'])))})")
    else:
        lines.append("- 금액은 계산하지 못했습니다(보류 또는 안내 범위).")
        for message in report.messages[:4]:
            lines.append(f"  · {message}")
    if report.missing:
        lines.append("- 아직 확인하지 못한 항목: " + ", ".join(FIELD_LABEL.get(m, m) for m in report.missing))
    lines += ["", f"※ {DISCLAIMER}", "※ 이 요약은 법적 판단이 아니며 결과를 보장하지 않습니다. 상담 전 원본 증빙으로 다시 확인해 주세요."]
    return "\n".join(lines)


def report_to_dict(report: HagwonReport, verified, state: CaseState) -> dict:
    kinds = {d.doc_id: d.kind for d in state.docs}
    evidence = [{"field": f, "doc_id": e.doc_id, "page": e.page, "quote": e.quote, "kind": kinds.get(e.doc_id, "other"),
                 "value": verified.doc.get(f, e.quote)} for f, evs in sorted(verified.evidence.items()) for e in evs]
    comparison = seller_comparison(report, state.seller_amount)
    result = report.result
    return {
        "decision": report.decision, "hold_reasons": report.hold_reasons, "missing": report.missing, "messages": report.messages,
        "questions": report.questions, "conflicts": report.conflicts, "rejected": [[f, REJECT_MESSAGES.get(why, "읽은 값을 인용으로 확인하지 못해 확정하지 않았어요.")] for f, why in report.rejected],
        "checklist": report.checklist, "draft": report.draft, "notices": report.notices,
        "reference_amounts": {k: str(v) for k, v in report.reference_amounts.items() if isinstance(v, Decimal)},
        "result": json.loads(result.model_dump_json()) if result else None,
        "amount": str(result.amount_rounded) if report.decision == "COMPLETE" and result and result.amount_rounded is not None else None,
        "evidence": evidence, "user_stated": sorted(report.user_stated), "comparison": comparison,
        "value_conflicts": report.value_conflicts, "evidence_disagreements": report.evidence_disagreements, "sources": report.sources, "reconcile_log": report.reconcile_log,
        "followups": followups(report, comparison),
        "counseling_summary": counseling_summary(report, state, evidence, comparison),
    }
