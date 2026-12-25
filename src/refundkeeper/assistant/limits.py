"""질문 하나에 쓰는 모델 호출 수, 전체 시간, 추가 행동, 도구 중복 호출의 상한. 병렬 담당이 함께 쓴다."""
from threading import Lock
from time import monotonic

from refundkeeper.assistant.subscription_cli import CliFailure, Role, Route, SubscriptionCli

MAX_MODEL_CALLS, MAX_SECONDS, MAX_EXTRA_ACTIONS = 6, 90.0, 2


class Budget:
    """SubscriptionCli 와 같은 available/call 을 제공하면서 상한을 코드로 강제한다."""

    def __init__(self, cli: SubscriptionCli, *, max_calls: int = MAX_MODEL_CALLS, seconds: float = MAX_SECONDS,
                 clock=monotonic):
        self.cli = cli
        self.max_calls = max_calls
        self.calls = 0
        self.actions = 0
        self.exhausted: str | None = None
        self._clock = clock
        self._deadline = clock() + seconds
        self._used: set[tuple[str, str]] = set()
        self._lock = Lock()

    def remaining(self) -> float:
        return max(0.0, self._deadline - self._clock())

    def _limit(self) -> str | None:
        if self.calls >= self.max_calls:
            return "model_calls"
        return "time" if self.remaining() <= 0 else None

    def available(self, role: Role) -> list[Route]:
        with self._lock:
            limit = self._limit()
            if limit:
                self.exhausted = self.exhausted or limit
                return []
        return self.cli.available(role)

    def call(self, route: Route, prompt: str) -> dict:
        with self._lock:
            limit = self._limit()
            if limit:
                self.exhausted = self.exhausted or limit
                raise CliFailure("limit")
            self.calls += 1
            timeout = min(self.remaining(), float(self.cli.settings.cli_timeout_seconds))
        return self.cli.call(route, prompt, timeout=timeout)

    def take_action(self) -> bool:
        with self._lock:
            if self.actions >= MAX_EXTRA_ACTIONS or self.remaining() <= 0:
                return False
            self.actions += 1
            return True

    def first_use(self, tool: str, arguments: str) -> bool:
        """같은 도구를 같은 입력으로 다시 부르지 않는다."""
        with self._lock:
            if (tool, arguments) in self._used:
                return False
            self._used.add((tool, arguments))
            return True
