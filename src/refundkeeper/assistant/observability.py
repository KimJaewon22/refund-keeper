"""선택적인 Langfuse 추적. 허용된 운영 메타데이터만 기록한다."""
import logging
from contextlib import contextmanager

from refundkeeper.config import Settings

logger = logging.getLogger(__name__)


class Observability:
    def __init__(self, client=None):
        self.client = client

    @classmethod
    def from_settings(cls, settings: Settings):
        if not (settings.langfuse_public_key and settings.langfuse_secret_key and settings.langfuse_base_url):
            return cls()
        try:
            from langfuse import Langfuse
            from opentelemetry.sdk.trace import TracerProvider
        except ImportError:
            logger.warning("Langfuse를 사용하려면 observability 추가 의존성을 설치하세요.")
            return cls()
        client = Langfuse(public_key=settings.langfuse_public_key, secret_key=settings.langfuse_secret_key,
                          base_url=settings.langfuse_base_url, tracer_provider=TracerProvider())
        return cls(client)

    @contextmanager
    def span(self, name: str):
        if self.client is None:
            yield None
            return
        failure = None
        with self.client.start_as_current_observation(as_type="span", name=name) as span:
            try:
                yield span
            except Exception as error:
                # 외부 트레이스에 예외 본문이나 스택이 붙지 않도록 고정 상태만 남긴다.
                span.update(metadata={"status": "error"})
                failure = error
        if failure is not None:
            raise failure

    def close(self) -> None:
        if self.client is not None:
            self.client.shutdown()
