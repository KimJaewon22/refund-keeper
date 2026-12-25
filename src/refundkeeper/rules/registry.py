"""규칙 버전 레지스트리 (명세 5.2). 규칙 ID·버전·출처·시행일·적용 조건."""
from datetime import date
from typing import Literal
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

SOURCES_DIR = Path(__file__).parent / "sources"


class RuleSource(BaseModel):
    rule_id: str
    name: str
    version: str
    status: str                       # current | superseded | reference_only
    article: str | None = None
    article_revised: str | None = None
    annex_revised: str | None = None  # 개정 표기. 시행일과 다름.
    decree: str | None = None           # 개정 대통령령 번호와 공포일
    effective_from: date | None = None  # None = 미확인 또는 시행 전. 개정 표기·공포일로 대체 금지(부칙·헤더의 시행일만).
    effective_to: date | None = None
    published_on: date | None = None    # 배포일·행정예고 시작일(시행일이 아님)
    comment_until: date | None = None   # 행정예고 종료일
    verification: str | None = None     # 원문 대조 전 자료의 한계 표시
    source_url: str | None = None
    article_url: str | None = None
    supersedes: str | None = None
    original_file: str | None = None
    original_text_file: str | None = None
    original_sha256: str | None = None
    retrieved_on: str | None = None
    # 직전 판본 대비 산식 차이. none 은 연혁 원문 대조로 확인된 경우에만. 기본 unknown.
    amount_impact: Literal["none", "unknown"] | None = None
    conditions: list[str] = Field(default_factory=list)


class Registry:
    def __init__(self, sources: list[RuleSource]):
        self._by_key = {(s.rule_id, s.version): s for s in sources}

    def get(self, rule_id: str, version: str) -> RuleSource:
        return self._by_key[(rule_id, version)]

    def latest(self, rule_id: str) -> RuleSource:
        """계산 시점 기준 최신 판본(status=current). 판본 선택(반환사유 발생일/신청일)은 법적 판단이라 하지 않는다."""
        cur = [s for (rid, _), s in self._by_key.items() if rid == rule_id and s.status == "current"]
        if len(cur) != 1:
            raise LookupError(f"{rule_id}: current 판본이 정확히 1개여야 함 (현재 {len(cur)}개)")
        return cur[0]

    def versions(self, rule_id: str) -> list[RuleSource]:
        return [s for (rid, _), s in self._by_key.items() if rid == rule_id]


@lru_cache
def get_registry() -> Registry:
    sources: list[RuleSource] = []
    for path in sorted(SOURCES_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for v in data["versions"]:
            sources.append(RuleSource(rule_id=data["rule_id"], name=data["name"], **v))
    return Registry(sources)
