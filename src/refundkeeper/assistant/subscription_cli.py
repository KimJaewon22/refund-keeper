"""로컬 PC의 구독 CLI만 호출한다. CLI 출력과 인증 정보는 앱 로그에 남기지 않는다."""
import json
import os
import re
import shutil
import subprocess
from base64 import b64encode
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Literal

from refundkeeper.config import Settings

Provider = Literal["codex", "claude"]
Role = Literal["supervisor", "worker", "extract", "review", "confirm"]
PROVIDERS: tuple[Provider, ...] = ("codex", "claude")
PLATFORM_ENV = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "HOME",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMDATA", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
})
MODEL_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,99}\Z")
IMAGE_NAME = re.compile(r"[A-Za-z0-9_-]+_p[1-9][0-9]*\.png\Z")


def process_env() -> dict[str, str]:
    # 공급자 키, 게이트웨이 설정, 프록시, 사용자 훅 설정은 물려주지 않는다.
    return {key: value for key, value in os.environ.items() if key.upper() in PLATFORM_ENV}


def executable(provider: Provider) -> str | None:
    if os.name != "nt":
        return shutil.which(provider)
    if native := shutil.which(provider + ".exe"):
        return native
    if provider == "codex" and (wrapper := shutil.which("codex.cmd")):
        # npm의 cmd 래퍼 대신 같은 설치의 네이티브 실행 파일을 직접 호출한다.
        package = Path(wrapper).parent / "node_modules" / "@openai" / "codex"
        pattern = "**/@openai/codex-win32-*/vendor/*/bin/codex.exe"
        targets = list(package.glob(pattern))
        if len(targets) == 1:
            return str(targets[0])
    return None


@dataclass(frozen=True)
class Route:
    provider: Provider
    model: str


class CliFailure(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _json_answer(text: str) -> dict:
    value = text.strip()
    if value.startswith("```") and value.endswith("```") and "\n" in value:
        value = value.split("\n", 1)[1][:-3].strip()
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("JSON 객체 응답 필요")
    return parsed


def _failure_code(message: str) -> str:
    text = message.casefold()
    if any(token in text for token in ("usage limit", "rate limit", "quota", "credit balance",
                                        "limit reached", "out of extra usage", "hit your limit")):
        return "quota"
    if "model" in text and any(token in text for token in (
            "not supported", "not found", "does not exist", "not available", "not allowed", "invalid")):
        return "model_unavailable"
    return "failed"


def _result(provider: Provider, output: str, *, streamed: bool) -> dict:
    if provider == "codex":
        events = [json.loads(line) for line in output.splitlines() if line.strip()]
        errors = [event for event in events if event.get("type") in {"error", "turn.failed"}]
        if errors:
            raise CliFailure(_failure_code(json.dumps(errors, ensure_ascii=False)))
        messages = [event["item"]["text"] for event in events if event.get("type") == "item.completed"
                    and event.get("item", {}).get("type") == "agent_message"]
        if not messages or not any(event.get("type") == "turn.completed" for event in events):
            raise ValueError("완료된 Codex 답변 없음")
        return _json_answer(messages[-1])
    events = [json.loads(line) for line in output.splitlines() if line.strip()] if streamed else [json.loads(output)]
    result = next(event for event in reversed(events) if event.get("type") == "result")
    if result.get("subtype") != "success" or result.get("is_error"):
        raise CliFailure(_failure_code(json.dumps(result, ensure_ascii=False)))
    return _json_answer(result["result"])


class SubscriptionCli:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._slots = BoundedSemaphore(settings.cli_parallel_calls)
        self._status_lock = Lock()
        self._statuses: dict[Provider, tuple[float, str]] = {}
        self._unavailable_models: set[Route] = set()

    def statuses(self, *, refresh: bool = False) -> dict[Provider, str]:
        if refresh:
            with self._status_lock:
                self._statuses.clear()
                self._unavailable_models.clear()
        return {provider: self.status(provider) for provider in PROVIDERS}

    def status(self, provider: Provider) -> str:
        if not self.settings.cli_enabled:
            return "disabled"
        with self._status_lock:
            now = monotonic()
            cached = self._statuses.get(provider)
            if cached and now - cached[0] < 20:
                return cached[1]
            result = self._auth_status(provider)
            self._statuses[provider] = monotonic(), result
            return result

    @staticmethod
    def _auth_status(provider: Provider) -> str:
        binary = executable(provider)
        if not binary:
            return "missing"
        args = ["login", "status"] if provider == "codex" else ["auth", "status", "--json"]
        try:
            with TemporaryDirectory(prefix="refundkeeper-cli-status-") as work:
                result = subprocess.run([binary, *args], cwd=work, input="", env=process_env(), shell=False,
                                        capture_output=True, encoding="utf-8", errors="replace", timeout=8)
            if provider == "codex":
                message = result.stdout + result.stderr
                return ("connected" if result.returncode == 0 and "Logged in using ChatGPT" in message.splitlines()
                        else "subscription_required")
            status = json.loads(result.stdout)
            return ("connected" if result.returncode == 0 and status.get("loggedIn") is True
                    and status.get("authMethod") == "claude.ai" and status.get("apiProvider") == "firstParty"
                    else "subscription_required")
        except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
            return "unavailable"

    def configured(self, role: Role) -> tuple[Route, ...]:
        s = self.settings
        values = {
            "supervisor": (("claude", s.cli_claude_supervisor_model), ("codex", s.cli_codex_supervisor_model)),
            "worker": (("codex", s.cli_codex_worker_model), ("claude", s.cli_claude_worker_model)),
            "extract": (("claude", s.cli_claude_extraction_model), ("codex", s.cli_codex_extraction_model)),
            "review": (("codex", s.cli_codex_worker_model),),
            "confirm": (("codex", s.cli_codex_confirmation_model),),
        }
        return tuple(Route(provider, name) for provider, name in values[role] if MODEL_NAME.fullmatch(name))

    def available(self, role: Role) -> list[Route]:
        return [route for route in self.configured(role) if self.status(route.provider) == "connected"
                and not self.model_unavailable(route)]

    def model_unavailable(self, route: Route) -> bool:
        with self._status_lock:
            return route in self._unavailable_models

    def call(self, route: Route, prompt: str, *, images: tuple[tuple[str, bytes], ...] = (),
             timeout: float | None = None) -> dict:
        limit = float(self.settings.cli_timeout_seconds) if timeout is None else timeout
        started = monotonic()
        if not MODEL_NAME.fullmatch(route.model) or self.model_unavailable(route):
            raise CliFailure("model_unavailable")
        if self.status(route.provider) != "connected":
            raise CliFailure("subscription_required")
        binary = executable(route.provider)
        if binary is None:
            raise CliFailure("missing")
        if not self._slots.acquire(timeout=limit):
            raise CliFailure("busy")
        try:
            with TemporaryDirectory(prefix="refundkeeper-cli-") as work:
                left = max(1.0, limit - (monotonic() - started))
                return self._invoke(binary, route, prompt, images, Path(work), left)
        except CliFailure as failure:
            if failure.code == "model_unavailable":
                with self._status_lock:
                    self._unavailable_models.add(route)
            raise
        except subprocess.TimeoutExpired:
            raise CliFailure("timeout") from None
        except OSError:
            raise CliFailure("unavailable") from None
        except (ValueError, IndexError, KeyError, AttributeError, TypeError, StopIteration):
            raise CliFailure("invalid_response") from None
        finally:
            self._slots.release()

    def _invoke(self, binary: str, route: Route, prompt: str, images: tuple[tuple[str, bytes], ...], work: Path,
                timeout: float) -> dict:
        if any(not IMAGE_NAME.fullmatch(name) for name, _ in images):
            raise CliFailure("invalid_input")
        streamed = route.provider == "claude" and bool(images)
        if route.provider == "codex":
            args = [binary, "--ask-for-approval", "never", "exec", "--ignore-user-config", "--ignore-rules",
                    "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", "--color", "never",
                    "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "hooks",
                    "--disable", "plugins", "--disable", "enable_mcp_apps", "--disable", "codex_apps_mcp_2026_07_28",
                    "-c", "project_doc_max_bytes=0", "--model", route.model, "--json"]
            for name, content in images:
                path = work / name
                path.write_bytes(content)
                args.extend(["--image", str(path)])
            args.extend(["--", "-"])
        else:
            args = [binary, "-p", "--safe-mode", "--restricted", "--strict-mcp-config", "--tools", "",
                    "--setting-sources", "", "--no-session-persistence", "--no-chrome", "--disable-slash-commands",
                    "--model", route.model, "--output-format", "stream-json" if streamed else "json"]
            if streamed:
                args.extend(["--input-format", "stream-json", "--verbose"])
                blocks = [{"type": "text", "text": prompt}]
                blocks.extend({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                "data": b64encode(content).decode("ascii")}} for _, content in images)
                prompt = json.dumps({"type": "user", "message": {"role": "user", "content": blocks},
                                     "parent_tool_use_id": None}, ensure_ascii=False) + "\n"
        result = subprocess.run(args, cwd=work, input=prompt, env=process_env(), shell=False, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        if result.returncode:
            raise CliFailure(_failure_code(result.stderr + result.stdout))
        if len(result.stdout) > 1_000_000:
            raise CliFailure("invalid_response")
        return _result(route.provider, result.stdout, streamed=streamed)
