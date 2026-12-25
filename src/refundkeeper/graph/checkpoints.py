"""기존 업로드 체크포인트에서 마스킹 전 OCR을 제거한다."""
from collections import defaultdict
from contextlib import closing, contextmanager
import sqlite3
from pathlib import Path

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from refundkeeper.extract.clauses import review_contract_pages
from refundkeeper.extract.pipeline import verify_items

# 체크포인트에 저장하는 프로젝트 모델·열거형만 명시적으로 복원한다.
# 알 수 없는 타입을 동적으로 가져오는 기본 동작과 pickle fallback은 허용하지 않는다.
_CHECKPOINT_TYPES = {
    "refundkeeper.graph.state": ("UserFacts", "UserReply", "Issue", "Snapshot"),
    "refundkeeper.extract.vlm": ("ExtractionChoice", "RawItem", "RawExtraction"),
    "refundkeeper.extract.pipeline": ("DocInput", "VerifiedItem", "VerifiedDocument", "ExtractionResult"),
    "refundkeeper.extract.ocr": ("OcrPage", "OcrWord"),
    "refundkeeper.extract.masking": ("MaskingReport", "MaskEvent", "ManualMaskRegion"),
    "refundkeeper.extract.repair": ("RepairTarget", "ExtractionHandoff"),
    "refundkeeper.schemas.case": ("Case", "ArrivalGrade", "Document", "DeductionItem"),
    "refundkeeper.schemas.field": ("Field", "FieldStatus", "Evidence"),
    "refundkeeper.schemas.promotion": ("Promotion", "PromotionType"),
    "refundkeeper.schemas.review": ("ContractDocumentReview", "RefundTermsReview"),
    "refundkeeper.schemas.result": ("ResultKind", "Applicability", "Reason", "ApplicabilityResult", "RuleResult"),
    "refundkeeper.schemas.draft": ("DraftKind", "Draft", "DraftReview", "DraftFinding"),
    "refundkeeper.rules.applicability": ("Industry", "ReturnReason", "VersionResolution", "ApplicabilityFacts"),
    "refundkeeper.rules.day_count": ("DayCountPolicy",),
    "refundkeeper.rules.deadline": ("DeadlineInfo",),
    "refundkeeper.seller_formula.check": ("Candidate", "SellerCheck"),
    "refundkeeper.evidence.log": ("EvidenceLogEntry",),
}


@contextmanager
def open_checkpoint_saver(path: Path):
    allowed = [(module, name) for module, names in _CHECKPOINT_TYPES.items() for name in names]
    serializer = JsonPlusSerializer(allowed_msgpack_modules=allowed, pickle_fallback=False)
    with closing(sqlite3.connect(str(path), check_same_thread=False)) as connection:
        yield SqliteSaver(connection, serde=serializer)


def scrub_upload_ocr(saver: SqliteSaver) -> None:
    """원문을 검증된 항목과 계약서 요약으로 바꾼 뒤 기존 SQLite 기록을 정리한다."""
    with saver.cursor() as cursor:
        cursor.execute("PRAGMA secure_delete = ON")
        if cursor.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return

        # 구형 앱은 실제 업로드의 모든 그래프 상태와 중간 쓰기에 OCR 원문을 기록했다.
        has_uploads = cursor.execute(
            "SELECT 1 FROM checkpoints WHERE thread_id LIKE 'upload:%' LIMIT 1"
        ).fetchone() is not None
        cursor.execute(
            "SELECT rowid, type, checkpoint FROM checkpoints WHERE thread_id LIKE 'upload:%'"
        )
        with saver.conn as connection:
            for rowid, encoding, blob in cursor:
                checkpoint = saver.serde.loads_typed((encoding, blob))
                state = checkpoint["channel_values"]
                raw_pages = state.pop("raw_pages", [])
                if not raw_pages:
                    continue
                pages_by_doc = defaultdict(list)
                for page in raw_pages:
                    pages_by_doc[page.doc_id].append(page)
                items_by_doc = defaultdict(list)
                for item in state.get("raw_items", []):
                    items_by_doc[item.doc_id].append(item)
                reviews = state.setdefault("contract_reviews", {})
                checked = state.setdefault("verified_docs", {})
                for doc in state.get("docs", []):
                    pages = pages_by_doc.get(doc.doc_id)
                    if not pages:
                        continue
                    if doc.kind == "contract":
                        reviews[doc.doc_id] = review_contract_pages(pages)
                    if items := items_by_doc.pop(doc.doc_id, []):
                        checked[doc.doc_id] = verify_items({doc.doc_id: doc.kind}, items, pages)
                if "raw_items" in state:
                    state["raw_items"] = [item for items in items_by_doc.values() for item in items]
                encoding, blob = saver.serde.dumps_typed(checkpoint)
                connection.execute("UPDATE checkpoints SET type = ?, checkpoint = ? WHERE rowid = ?",
                                   (encoding, blob, rowid))

            connection.execute(
                "DELETE FROM writes WHERE thread_id LIKE 'upload:%' AND channel = 'raw_pages'"
            )

    if has_uploads:
        with saver.cursor(transaction=False) as cursor:
            cursor.execute("VACUUM")
            if cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise RuntimeError("기존 OCR 원문이 든 SQLite 기록을 정리하지 못했습니다.")
    with saver.cursor() as cursor:
        cursor.execute("PRAGMA user_version = 1")
