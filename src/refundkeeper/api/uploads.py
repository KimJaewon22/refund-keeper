"""사용자가 올린 증빙 이미지의 임시 보관. 원본은 처리 중에만 두고 사건이 끝나면 지운다.

보안 원칙: 파일 이름·경로는 모두 서버가 만든다(사용자 문자열을 경로에 쓰지 않는다).
PNG/JPEG만 받고 크기·쪽수·픽셀 수를 제한하며, PNG 로 다시 저장해 EXIF 같은 메타데이터를 버린다.
"""
import io
import re
import shutil
import time
from pathlib import Path
from threading import Lock
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from refundkeeper.extract.pipeline import DocInput

MAX_FILE_BYTES = 10 * 1024 * 1024        # 파일 하나
MAX_PIXELS = 40_000_000                  # 가로×세로 상한(압축 폭탄 방지)
MAX_PAGES_PER_DOC = 10
MAX_DOCS = 6
MAX_TOTAL_PAGES = 30
MAX_ACTIVE_UPLOADS = 20                  # 동시에 남아 있는 임시 업로드 수 상한
KINDS = ("contract", "receipt", "termination_notice", "message_capture", "registered_mail", "seller_reply", "other")
ALLOWED_FORMATS = {"PNG", "JPEG"}
UPLOAD_ID = re.compile(r"^[0-9a-f]{32}$")
STALE_SECONDS = 24 * 60 * 60             # 마지막 사용 후 24시간이 지난 임시 폴더는 새 업로드를 만들 때·시작 때 지운다


class UploadError(ValueError):
    """사용자에게 그대로 보여 줘도 되는 업로드 거절 사유."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class UploadStore:
    def __init__(self, base: Path):
        self.base = base
        self._lock = Lock()
        self.purge_stale()

    def purge_stale(self) -> None:
        if not self.base.exists():
            return
        cutoff = time.time() - STALE_SECONDS
        for child in self.base.iterdir():
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)

    def _directory(self, upload_id: str) -> Path:
        if not UPLOAD_ID.fullmatch(upload_id):
            raise UploadError("올바르지 않은 업로드 번호입니다.", 404)
        directory = self.base / upload_id
        if not directory.is_dir():
            raise UploadError("업로드가 없거나 이미 삭제되었습니다.", 404)
        return directory

    def create(self) -> str:
        with self._lock:
            self.purge_stale()   # 새 업로드 때 정리하되 동시에 쓰고 있는 폴더와 경쟁하지 않는다.
            active = [p for p in self.base.iterdir() if p.is_dir()] if self.base.exists() else []
            if len(active) >= MAX_ACTIVE_UPLOADS:
                raise UploadError("진행 중인 업로드가 너무 많습니다. 잠시 뒤에 다시 시도해 주세요.", 429)
            upload_id = uuid4().hex
            (self.base / upload_id).mkdir(parents=True)
            return upload_id

    def add_page(self, upload_id: str, kind: str, data: bytes, doc_id: str | None = None) -> tuple[str, int]:
        """이미지 한 쪽을 저장하고 (doc_id, 쪽 번호)를 돌려준다. doc_id 가 없으면 새 문서를 만든다."""
        if kind not in KINDS:
            raise UploadError("문서 종류를 확인해 주세요.")
        if not data:
            raise UploadError("빈 파일입니다.")
        if len(data) > MAX_FILE_BYTES:
            raise UploadError(f"파일은 {MAX_FILE_BYTES // (1024 * 1024)}MB 이하여야 합니다.", 413)
        png = _validated_png(data)
        with self._lock:
            directory = self._directory(upload_id)
            if (directory / "case.txt").exists():
                raise UploadError("이미 사건에 붙인 업로드는 수정할 수 없습니다.", 409)
            existing = _doc_folders(directory)
            if doc_id is None:
                if len(existing) >= MAX_DOCS:
                    raise UploadError(f"문서는 {MAX_DOCS}개까지 올릴 수 있습니다.", 409)
                doc_id = f"doc{len(existing) + 1}"
            elif doc_id not in {folder.name for folder in existing}:
                raise UploadError("이어 붙일 문서를 찾을 수 없습니다.", 404)
            if sum(len(list(folder.glob("*.png"))) for folder in existing) >= MAX_TOTAL_PAGES:
                raise UploadError(f"전체 {MAX_TOTAL_PAGES}쪽까지 올릴 수 있습니다.", 409)
            folder = directory / doc_id
            folder.mkdir(exist_ok=True)
            pages = sorted(folder.glob("*.png"))
            if len(pages) >= MAX_PAGES_PER_DOC:
                raise UploadError(f"문서 하나는 {MAX_PAGES_PER_DOC}쪽까지 올릴 수 있습니다.", 409)
            if pages and (folder / "kind.txt").read_text(encoding="utf-8") != kind:
                raise UploadError("같은 문서에는 같은 종류의 쪽만 붙일 수 있습니다.", 409)
            if kind == "contract" and any(path.read_bytes() == png for path in pages):
                raise UploadError("같은 계약서 쪽을 이미 올렸습니다. 빠진 쪽의 이미지를 올려 주세요.", 409)
            page = len(pages) + 1
            (folder / f"{doc_id}_p{page}.png").write_bytes(png)
            (folder / "kind.txt").write_text(kind, encoding="utf-8")
            directory.touch()
            return doc_id, page

    def docs(self, upload_id: str) -> list[DocInput]:
        with self._lock:
            return self._read_docs(self._directory(upload_id))

    @staticmethod
    def _read_docs(directory: Path) -> list[DocInput]:
        docs = []
        for folder in _doc_folders(directory):
            pages = sorted(folder.glob("*.png"), key=lambda p: int(p.stem.rsplit("_p", 1)[1]))
            if pages:
                docs.append(DocInput(doc_id=folder.name, kind=(folder / "kind.txt").read_text(encoding="utf-8"),
                                     pages=pages))
        return docs

    def claim(self, upload_id: str, case_id: str) -> list[DocInput]:
        with self._lock:
            directory = self._directory(upload_id)
            owner = directory / "case.txt"
            if owner.exists() and owner.read_text(encoding="utf-8") != case_id:
                raise UploadError("이미 다른 사건에 붙인 업로드입니다.", 409)
            docs = self._read_docs(directory)
            if not docs:
                raise UploadError("올린 증빙이 없습니다. 이미지를 한 장 이상 올려 주세요.")
            owner.write_text(case_id, encoding="utf-8")
            directory.touch()   # 사건에 붙인 시점부터 보존 시간을 센다
            return docs

    def discard_last_document(self, upload_id: str, doc_id: str) -> bool:
        """시작 전 여러 쪽 업로드가 실패했을 때 해당 문서만 되돌린다."""
        with self._lock:
            directory = self._directory(upload_id)
            if (directory / "case.txt").exists():
                raise UploadError("이미 사건에 붙인 업로드는 수정할 수 없습니다.", 409)
            folders = _doc_folders(directory)
            if not folders or folders[-1].name != doc_id:
                raise UploadError("마지막으로 올린 문서만 취소할 수 있습니다.", 409)
            try:
                shutil.rmtree(folders[-1])
            except OSError as exc:
                raise UploadError("실패한 업로드를 정리하지 못했습니다. 올린 자료를 초기화해 주세요.", 503) from exc
            directory.touch()
            return True

    def ids_for_docs(self, docs: list[DocInput]) -> set[str]:
        ids = set()
        for doc in docs:
            for page in doc.pages:
                if page.is_relative_to(self.base):
                    parts = page.relative_to(self.base).parts
                    if len(parts) == 3 and UPLOAD_ID.fullmatch(parts[0]):
                        ids.add(parts[0])
        return ids

    def delete_for_case(self, case_id: str) -> int:
        """이 사건에 붙인 업로드 원본 폴더를 모두 지운다(처리 전·중단된 사건의 원본 포함). 지우지 못하면 OSError."""
        removed = 0
        with self._lock:
            if not self.base.exists():
                return 0
            for directory in [p for p in self.base.iterdir() if p.is_dir()]:
                owner = directory / "case.txt"
                if owner.is_file() and owner.read_text(encoding="utf-8") == case_id:
                    shutil.rmtree(directory)
                    removed += 1
        return removed

    def delete(self, upload_id: str, *, for_case: bool = False) -> bool:
        with self._lock:
            if not UPLOAD_ID.fullmatch(upload_id):
                return False
            directory = self.base / upload_id
            if not directory.is_dir():
                return False
            if not for_case and (directory / "case.txt").exists():
                raise UploadError("사건에서 사용 중인 업로드입니다.", 409)
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                raise UploadError("원본을 지우지 못했습니다. 잠시 뒤에 다시 시도해 주세요.", 503) from exc
            return True


def _doc_folders(directory: Path) -> list[Path]:
    return sorted((p for p in directory.iterdir() if p.is_dir()), key=lambda p: int(p.name.removeprefix("doc") or 0))


def _validated_png(data: bytes) -> bytes:
    """내용(파일 서명)으로 형식을 판별하고 실제로 디코딩해 본 뒤 PNG 로 다시 인코딩한다. 확장자·Content-Type 은 믿지 않는다."""
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in ALLOWED_FORMATS:
                raise UploadError("PNG 또는 JPG 이미지만 올릴 수 있습니다.")
            width, height = probe.size
            if width * height > MAX_PIXELS:
                raise UploadError("이미지 해상도가 너무 큽니다.")
            if width < 200 or height < 200:
                raise UploadError("이미지가 너무 작아 글자를 읽기 어렵습니다.")
            probe.load()
            image = ImageOps.exif_transpose(probe).convert("RGB")
    except UploadError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise UploadError("이미지를 읽을 수 없습니다. PNG 또는 JPG 파일인지 확인해 주세요.") from exc
    out = io.BytesIO()
    image.save(out, format="PNG")          # 새로 저장하므로 EXIF·GPS 등 메타데이터가 남지 않는다
    return out.getvalue()
