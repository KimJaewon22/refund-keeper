"""환경설정. 키·비밀번호는 .env 에서만 읽는다(커밋 금지)."""
from decimal import ROUND_HALF_UP, ROUND_DOWN, ROUND_HALF_EVEN
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./refundkeeper.sqlite3"
    vlm_provider: str = ""
    vlm_model: str = ""
    vlm_api_key: str = ""
    ollama_vlm_url: str = "http://127.0.0.1:11434"
    supervisor_model: str = ""
    supervisor_text_url: str = "http://127.0.0.1:11434/v1"
    # 본인 PC에서 구독 CLI를 자동 호출하도록 명시적으로 켠다.
    cli_enabled: bool = False
    cli_timeout_seconds: int = Field(default=60, ge=1, le=180)
    cli_parallel_calls: int = Field(default=1, ge=1, le=4)
    cli_codex_supervisor_model: str = "gpt-6.2-astra"
    cli_codex_worker_model: str = "gpt-6.2-sol"
    cli_claude_supervisor_model: str = "claude-opus-5-5"
    cli_claude_extraction_model: str = "claude-sonnet-5-5"
    # TODO(NEEDS_CONFIRMATION): 모델 배정 표의 제안 역할은 사용자 설정으로 활성화한다.
    cli_claude_worker_model: str = ""
    cli_codex_extraction_model: str = ""
    cli_codex_confirmation_model: str = ""
    retrieval_embedding_model: str = ""
    retrieval_embed_url: str = "http://127.0.0.1:11434/api/embed"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = ""
    # TODO(열린 질문 1): 별표 원문에 원 미만 처리 규정이 있는지 확인 전까지 임시 기본값.
    rounding_mode: Literal["ROUND_HALF_UP", "ROUND_DOWN", "ROUND_HALF_EVEN"] = "ROUND_HALF_UP"

    # 기본값 근거: 법령이 아니라 총 이용일수와의 규약 일관성(양 끝 포함: 경과일수 = 해지일 − 시작일 + 1).
    # 법적으로 어느 방식이 맞는지는 확인되지 않았다. 계약서 명시가 있으면 그것이 우선(TODO: 추출 미구현).
    day_count_policy: Literal["exclusive_end", "inclusive_end"] = "inclusive_end"

    # 반환사유 발생일로 쓸 날짜. 법적으로 어느 쪽이 맞는지는 정하지 않았다(TODO). 두 기준의 금액을 모두 표시한다.
    reason_date_basis: Literal["requested_at", "arrived_at"] = "requested_at"
    # 프로모션 열린 질문(TODO: 법령 해석 필요, 임의 결정 금지). 기본 unresolved 는 어느 쪽도 고르지 않고
    # 가능한 해석을 모두 병기하며 NEEDS_CONFIRMATION 으로 표시한다.
    # 서비스 기간이 있을 때 일할 계산 분모: paid_only(유료 기간) | with_service(서비스 포함 총기간)
    service_period_denominator: Literal["unresolved", "paid_only", "with_service"] = "unresolved"
    # 사은품·부가서비스 가치를 환불액에서 공제할 수 있는가. 이 설정은 공제 변형(gift_value_deducted)을 보여줄지만 정한다
    # ('disallow' 면 숨김). 공식 금액은 바꾸지 않는다(법 해석을 설정값으로 대신하지 않는다).
    # 주의: 'allow' 는 'unresolved' 와 동작이 같다(변형을 보여 줌). 값이 달라지는 것은 'disallow' 뿐이다.
    gift_deduction: Literal["unresolved", "allow", "disallow"] = "unresolved"
    # 페이백·캐시백을 실질 결제액에서 차감해 볼 것인가. 변형(payback_deducted)을 보여줄지만 정한다('ignore' 면 숨김).
    # 'reduce_paid' 도 'unresolved' 와 동작이 같다. 헤드라인 금액을 바꾸지 않는다(확정 해석이 아니므로).
    payback_treatment: Literal["unresolved", "reduce_paid", "ignore"] = "unresolved"
    # 학원·교습소 제한 범위 지원(학원법 시행령 별표 4). 독립적으로 끌 수 있으며 기본은 꺼짐이다. 꺼져 있으면 학원 코드 경로는
    # 실행되지 않아 헬스장·PT 동작과 결과가 이전과 같다. 켜려면 환경변수 HAGWON_ENABLED=true.
    hagwon_enabled: bool = False
    # 한 번의 실행에서 사용자에게 다시 묻는 최대 횟수. 넘으면 보류 결과로 종료한다.
    max_interrupts: int = 8
    # 마스킹 확인을 반복해서 요청하는 최대 횟수. 넘으면 외부 전송 없이 보류 결과로 종료한다.
    max_masking_prompts: int = 5

    def rounding(self) -> str:
        return {"ROUND_HALF_UP": ROUND_HALF_UP, "ROUND_DOWN": ROUND_DOWN,
                "ROUND_HALF_EVEN": ROUND_HALF_EVEN}[self.rounding_mode]
