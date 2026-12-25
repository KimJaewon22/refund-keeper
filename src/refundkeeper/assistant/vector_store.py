"""공개 원문 근거의 임베딩을 PostgreSQL에 저장해 검색 후보 순서를 보완한다."""
import hashlib
import logging
import math
from collections.abc import Sequence

import httpx
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from refundkeeper.assistant.model import require_loopback
from refundkeeper.assistant.retrieval import SourceHit, corpus
from refundkeeper.config import Settings
from refundkeeper.rules.registry import get_registry

logger = logging.getLogger(__name__)

RANK = text("""
    SELECT source_key FROM refundkeeper_source_embeddings
    WHERE model = :model AND source_key IN :keys
      AND vector_dims(embedding) = :dimensions
    ORDER BY embedding <=> CAST(:query AS vector), source_key
""").bindparams(bindparam("keys", expanding=True))
UPSERT = text("""
    INSERT INTO refundkeeper_source_embeddings (model, source_key, embedding)
    VALUES (:model, :source_key, CAST(:vector AS vector))
    ON CONFLICT (model, source_key) DO UPDATE SET embedding = EXCLUDED.embedding
""")


def _key(hit: SourceHit) -> str:
    contents = f"{hit.rule_id}\n{hit.version}\n{hit.section}\n{hit.excerpt}"
    return hashlib.sha256(contents.encode()).hexdigest()


class PublicVectorStore:
    def __init__(self, settings: Settings):
        require_loopback(settings.retrieval_embed_url)
        url = make_url(settings.database_url)
        if url.get_backend_name() != "postgresql" or url.host not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("벡터 검색에는 로컬 PostgreSQL 연결이 필요합니다.")
        self.engine = create_engine(url, connect_args={"connect_timeout": 3})
        self.embed_url = settings.retrieval_embed_url
        self.model = settings.retrieval_embedding_model

    def _embed(self, texts: list[str]) -> list[list[float]]:
        response = httpx.post(self.embed_url, json={"model": self.model, "input": texts},
                              timeout=5, trust_env=False)
        response.raise_for_status()
        data = response.json()["embeddings"]
        if not isinstance(data, list) or len(data) != len(texts):
            raise ValueError("임베딩 응답 개수가 입력과 다릅니다.")
        vectors = [[float(value) for value in item] for item in data]
        if any(not 0 < len(v) <= 16000 or len(v) != len(vectors[0]) or not any(v) or
               not all(math.isfinite(x) for x in v) for v in vectors):
            raise ValueError("임베딩 차원이나 값이 올바르지 않습니다.")
        return vectors

    @staticmethod
    def _literal(vector: Sequence[float]) -> str:
        return "[" + ",".join(map(str, vector)) + "]"

    def index(self, documents: Sequence[SourceHit]) -> int:
        if not documents:
            return 0
        embeddings = self._embed([f"{hit.section}\n{hit.excerpt}" for hit in documents])
        rows = [{"model": self.model, "source_key": _key(hit), "vector": self._literal(vector)}
                for hit, vector in zip(documents, embeddings, strict=True)]
        with self.engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS refundkeeper_source_embeddings (
                    model text NOT NULL, source_key text NOT NULL, embedding vector NOT NULL,
                    PRIMARY KEY (model, source_key)
                )
            """))
            connection.execute(UPSERT, rows)
        return len(rows)

    def rerank(self, question: str, candidates: list[SourceHit]) -> list[SourceHit] | None:
        if len(candidates) < 2:
            return None
        by_key = {_key(hit): hit for hit in candidates}
        try:
            query, = self._embed([question])
            with self.engine.connect() as connection:
                keys = list(connection.scalars(RANK, {"model": self.model, "keys": list(by_key),
                                                      "query": self._literal(query), "dimensions": len(query)}))
        except (SQLAlchemyError, httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
            logger.warning("벡터 검색을 사용할 수 없어 키워드 검색 결과를 사용합니다.")
            return None
        return [by_key[key] for key in keys] if set(keys) == by_key.keys() else None


def main() -> None:
    settings = Settings()
    if not settings.retrieval_embedding_model:
        raise SystemExit("RETRIEVAL_EMBEDDING_MODEL을 설정하세요.")
    store = PublicVectorStore(settings)
    try:
        version = get_registry().latest("gym_annex3_2").version
        print(f"공개 근거 임베딩 {store.index(corpus(version))}개 저장")
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
