"""선택적인 로컬 텍스트 모델. 모델에게 분류용 문자열과 허용된 선택지를 준다."""
import json
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx


def require_loopback(url: str) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("모델 서버 URL은 로컬 주소를 사용해야 합니다.")


class LocalTextRouter:
    def __init__(self, url: str, model: str):
        require_loopback(url)
        self.url = f"{url.rstrip('/')}/chat/completions"
        self.model = model

    def choose(self, instruction: str, question: str, options: Mapping[str, str]) -> str | None:
        try:
            response = httpx.post(
                self.url, timeout=5, trust_env=False,
                json={"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                      "messages": [
                          {"role": "system", "content": f'{instruction} 허용된 선택지 하나를 JSON {{"choice":"ID"}}로 답한다.'},
                          {"role": "user", "content": json.dumps({"question": question, "options": dict(options)},
                                                               ensure_ascii=False)},
                      ]},
            )
            response.raise_for_status()
            choice = json.loads(response.json()["choices"][0]["message"]["content"])["choice"]
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
            return None
        return choice if isinstance(choice, str) and choice in options else None
