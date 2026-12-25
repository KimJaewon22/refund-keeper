"""사건과 계산 이력을 저장하는 앱 DB. 그래프 체크포인터는 실행 재개를 담당한다."""

from sqlalchemy import (
    JSON, Column, ForeignKey, ForeignKeyConstraint, Integer, MetaData, String,
    Table, create_engine, delete, insert, select, update,
)
from sqlalchemy import event as sql_event

from refundkeeper.graph.state import Snapshot
from refundkeeper.schemas.field import Field

metadata = MetaData()
cases = Table(
    "cases", metadata,
    Column("case_id", String(128), primary_key=True),
    Column("thread_id", String(128), nullable=False, unique=True),
    Column("status", String(20), nullable=False),
)
versions = Table(
    "case_versions", metadata,
    Column("case_id", ForeignKey("cases.case_id"), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("snapshot", JSON, nullable=False),
)
fields = Table(
    "case_fields", metadata,
    Column("case_id", String(128), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("name", String(80), primary_key=True),
    Column("payload", JSON, nullable=False),
    ForeignKeyConstraint(["case_id", "version"], ["case_versions.case_id", "case_versions.version"]),
)
evidence = Table(
    "field_evidence", metadata,
    Column("case_id", String(128), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("name", String(80), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("payload", JSON, nullable=False),
    ForeignKeyConstraint(["case_id", "version", "name"],
                         ["case_fields.case_id", "case_fields.version", "case_fields.name"]),
)
results = Table(
    "rule_results", metadata,
    Column("case_id", String(128), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("rule_id", String(128), nullable=False),
    Column("rule_version", String(128), nullable=False),
    Column("payload", JSON, nullable=False),
    ForeignKeyConstraint(["case_id", "version"], ["case_versions.case_id", "case_versions.version"]),
)
drafts = Table(
    "draft_versions", metadata,
    Column("case_id", String(128), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("kind", String(40), primary_key=True),
    Column("payload", JSON, nullable=False),
    ForeignKeyConstraint(["case_id", "version"], ["case_versions.case_id", "case_versions.version"]),
)
events = Table(
    "case_events", metadata,
    Column("case_id", ForeignKey("cases.case_id"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("payload", JSON, nullable=False),
)


class CaseStore:
    def __init__(self, url: str):
        self.engine = create_engine(url)
        if self.engine.dialect.name == "sqlite":
            @sql_event.listens_for(self.engine, "connect")
            def enable_foreign_keys(connection, _record):
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA secure_delete=ON")
        metadata.create_all(self.engine)

    def save(self, *, case_id: str, thread_id: str, status: str,
             history: list[Snapshot], event_log: list[dict[str, str]]) -> None:
        """체크포인트 전체에서 새 레코드만 반영한다. 실패하면 이 트랜잭션을 재시도할 수 있다."""
        with self.engine.begin() as connection:
            query = select(cases.c.thread_id).where(cases.c.case_id == case_id).with_for_update()
            owner = connection.scalar(query)
            if owner is None:
                connection.execute(insert(cases).values(case_id=case_id, thread_id=thread_id, status=status))
            elif owner == thread_id:
                connection.execute(update(cases).where(cases.c.case_id == case_id).values(status=status))
            else:
                raise ValueError("사건에 연결된 실행 식별자가 다릅니다.")
            saved = set(connection.scalars(select(versions.c.version).where(versions.c.case_id == case_id)))
            for snapshot in history:
                if snapshot.version not in saved:
                    self._save_version(connection, snapshot)
            positions = set(connection.scalars(select(events.c.position).where(events.c.case_id == case_id)))
            for position, payload in enumerate(event_log):
                if position not in positions:
                    connection.execute(insert(events).values(case_id=case_id, position=position, payload=payload))

    @staticmethod
    def _save_version(connection, snapshot: Snapshot) -> None:
        key = {"case_id": snapshot.case.case_id, "version": snapshot.version}
        connection.execute(insert(versions).values(**key, snapshot=snapshot.model_dump(mode="json")))
        for name in type(snapshot.case).model_fields:
            value = getattr(snapshot.case, name)
            if isinstance(value, Field):
                field_key = {**key, "name": name}
                connection.execute(insert(fields).values(
                    **field_key, payload=value.model_dump(mode="json", exclude={"evidence"})))
                for position, source in enumerate(value.evidence):
                    connection.execute(insert(evidence).values(
                        **field_key, position=position, payload=source.model_dump(mode="json")))
        connection.execute(insert(results).values(
            **key, rule_id=snapshot.result.rule_id, rule_version=snapshot.result.rule_version,
            payload=snapshot.result.model_dump(mode="json")))
        for draft in snapshot.drafts:
            connection.execute(insert(drafts).values(
                **key, kind=draft.kind, payload=draft.model_dump(mode="json")))

    def delete(self, case_id: str) -> bool:
        """사건과 모든 버전·필드·근거·결과·초안·이벤트를 지운다(외래 키 순서대로). 없었으면 False.

        그래프 체크포인트와 마스킹 이미지는 여기서 지우지 않는다(DemoService.delete_case 가 함께 처리)."""
        with self.engine.begin() as connection:
            if connection.scalar(select(cases.c.case_id).where(cases.c.case_id == case_id)) is None:
                return False
            for table in (drafts, evidence, results, fields, versions, events):
                connection.execute(delete(table).where(table.c.case_id == case_id))
            connection.execute(delete(cases).where(cases.c.case_id == case_id))
        return True

    def thread_for(self, case_id: str) -> str | None:
        with self.engine.connect() as connection:
            return connection.scalar(select(cases.c.thread_id).where(cases.c.case_id == case_id))

    def checkpoint_deleted_data(self) -> None:
        if self.engine.dialect.name == "sqlite":
            with self.engine.connect() as connection:
                if connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal":
                    if connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                        raise OSError("삭제 후 SQLite WAL 파일 정리를 완료하지 못했습니다.")

    def history(self, case_id: str) -> list[Snapshot]:
        with self.engine.connect() as connection:
            rows = connection.scalars(
                select(versions.c.snapshot).where(versions.c.case_id == case_id).order_by(versions.c.version))
            return [Snapshot.model_validate(row) for row in rows]
