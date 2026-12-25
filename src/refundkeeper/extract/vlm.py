"""외부 VLM/LLM 어댑터 인터페이스. 제공자·모델은 환경변수(VLM_PROVIDER, VLM_MODEL, VLM_API_KEY)로 주입한다.

- VLM 은 증빙 읽기와 필드 추출만 한다. 금액·기한 계산, 법적 결론은 하지 않는다.
- 외부로 보내는 입력은 마스킹된 이미지/텍스트뿐이어야 한다(ingest_and_extract 가 마스킹본만 넘긴다).
- 제공자는 아직 미정이다(열린 질문 6). 지금은 인터페이스, 미설정 오류, 테스트용 대역(ScriptedVlm)만 있다.
"""
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field, model_validator

from refundkeeper.config import Settings
from refundkeeper.extract.prompts import BASE_INSTRUCTIONS


class VlmNotConfigured(RuntimeError):
    pass


class MaskingNotConfirmed(RuntimeError):
    """사용자가 마스킹 결과를 확인하기 전에는 외부 VLM 으로 아무것도 보낼 수 없다(하드 게이트)."""


OLLAMA_MODELS = ("qwen3-vl:4b-instruct", "qwen3-vl:8b-instruct", "qwen3.5:4b", "gemma4:e4b")
CliProvider = Literal["codex", "claude"]
CLI_LABELS: dict[CliProvider, str] = {"codex": "Codex CLI", "claude": "Claude Code"}


class ExtractionChoice(BaseModel):
    mode: Literal["demo", "cli", "cli_auto", "ollama"] = "demo"
    cli: CliProvider = "codex"
    cli_model: str = Field(default="", max_length=100)
    review_cli: CliProvider | None = None
    review_cli_model: str = Field(default="", max_length=100)
    # 로컬 VLM 모델. 구독 CLI 자동 추출(cli_auto)로 실제 읽은 사건은 None 으로 기록해 쓰지 않은 기본값이 남지 않게 한다.
    model: Literal["qwen3-vl:4b-instruct", "qwen3-vl:8b-instruct", "qwen3.5:4b", "gemma4:e4b"] | None = (
        "qwen3-vl:4b-instruct")
    reviewed_by: str = ""  # 자동 경로에서 실제로 교차 검토한 CLI·모델 표시(없으면 빈 값)

    @model_validator(mode="after")
    def validate_cli_roles(self) -> "ExtractionChoice":
        if self.mode == "ollama" and self.model is None:
            raise ValueError("로컬 추출에는 모델을 선택해 주세요.")
        if self.review_cli is not None and (self.mode != "cli" or self.review_cli == self.cli):
            raise ValueError("교차 검토에는 1차 추출과 다른 CLI를 선택해 주세요.")
        if (self.cli_model and self.mode not in {"cli", "cli_auto"}) or (self.review_cli_model and self.review_cli is None):
            raise ValueError("CLI 모델을 사용할 역할을 먼저 선택해 주세요.")
        return self


def cli_model_label(provider: CliProvider, model: str) -> str:
    return f"{CLI_LABELS[provider]} · {model or 'CLI에서 선택한 모델'}"


class RawItem(BaseModel):
    """VLM 이 돌려주는 추출 항목. 값은 문자열이며 타입 변환·검증은 코드가 한다."""
    field: str                 # Case 의 필드 이름 (paid_amount 등)
    value: str | None = None
    doc_id: str
    page: int = Field(ge=1)
    quote: str                 # 원문에서 그대로 옮긴 문구 (코드가 OCR 원문에서 검증)
    # 값 바로 옆(같은 줄·같은 행)에 적힌 항목 이름 원문. 코드의 낱말 단서 표에 없는 낯선 이름일 때만 쓰이며, 코드가 같은 줄에
    # 실제로 있는지·다른 항목의 이름이 아닌지 확인한 뒤에야 인정한다(모델의 해석을 코드가 검증).
    label: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)


class RawExtraction(BaseModel):
    items: list[RawItem] = Field(default_factory=list)
    model: str = ""


EXTRACTION_INSTRUCTIONS = BASE_INSTRUCTIONS  # 호환용 별칭. 지시문의 단일 출처는 extract/prompts.py


class VlmAdapter(Protocol):
    name: str

    def extract(self, masked_images: list[Path], masked_text: str, doc_kinds: dict[str, str]) -> RawExtraction:
        """masked_images/masked_text 는 마스킹이 끝난 입력이어야 한다."""
        ...


class UnconfiguredVlm:
    name = "unconfigured"

    def extract(self, masked_images, masked_text, doc_kinds):
        raise VlmNotConfigured("VLM 제공자가 설정되지 않았습니다(.env 의 VLM_PROVIDER/VLM_MODEL).")


class ScriptedVlm:
    """테스트 대역: 미리 정해진 RawExtraction 을 돌려준다. 실제 VLM 성능에 대해서는 아무것도 보여주지 않는다."""
    name = "scripted-test-double"

    def __init__(self, result: RawExtraction):
        self._result = result

    def extract(self, masked_images, masked_text, doc_kinds):
        return self._result


def get_vlm(settings: Settings | None = None) -> VlmAdapter:
    s = settings or Settings()
    if not s.vlm_provider:
        return UnconfiguredVlm()
    # TODO(열린 질문 6): 제공자 확정 후 여기에 어댑터를 등록한다. 모델명은 s.vlm_model 로 주입.
    raise VlmNotConfigured(f"지원하지 않는 VLM_PROVIDER: {s.vlm_provider!r} (아직 어댑터 없음)")


class GatedVlm:
    """외부 전송 하드 게이트. 보내려는 모든 문서에 대해 '사용자가 확인한 마스킹 지문'이 현재 마스킹 결과의 지문과
    일치할 때만 내부 어댑터를 호출한다. 하나라도 어긋나면 MaskingNotConfirmed 를 던지고 아무것도 전송하지 않는다."""

    def __init__(self, inner: VlmAdapter):
        self.inner = inner
        self.name = getattr(inner, "name", "?")

    def extract(self, masked_images, masked_text, doc_kinds, *, approvals: dict[str, str] | None,
                expected: dict[str, str]) -> RawExtraction:
        require_masking(doc_kinds, approvals, expected)
        return self.inner.extract(masked_images, masked_text, doc_kinds)


def require_masking(doc_ids, approvals: dict[str, str] | None, expected: dict[str, str]) -> None:
    missing = [d for d in doc_ids if not expected.get(d) or not approvals or approvals.get(d) != expected[d]]
    if missing or not doc_ids:
        raise MaskingNotConfirmed(f"마스킹 확인을 다시 진행해 주세요: {sorted(missing)}")
