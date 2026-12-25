"""로컬 OCR. 외부 전송 전 민감정보 마스킹과 quote 검증의 기준 텍스트를 만든다.

엔진은 OcrEngine 인터페이스 뒤에 둔다.
- WindowsOcr: Windows 내장 OCR(ko). 선택 의존성 `ocr-windows`. 이 개발 PC에서 사용.
- TesseractOcr: pytesseract + 시스템 tesseract(kor). 선택 의존성 `ocr-tesseract`. 환경변수로 경로 지정:
  RK_TESSERACT_CMD(실행 파일), RK_TESSDATA(kor.traineddata 폴더). 미설치 시 사용 불가.
- PaddleOcr: paddleocr(korean). 선택 의존성이며 Python 버전 제약이 있다(미설치 시 OcrUnavailable).
- 엔진을 바꾸면 인식 오류 양상이 달라지므로 eval 에서 엔진명도 기록할 것.
"""
import asyncio
import csv
import os
import subprocess
from io import StringIO
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field


class OcrUnavailable(RuntimeError):
    pass


class OcrWord(BaseModel):
    text: str
    bbox: tuple[float, float, float, float]  # x0, y0, x1, y1 (픽셀)
    line: int


class OcrPage(BaseModel):
    doc_id: str
    page: int
    width: int
    height: int
    engine: str
    words: list[OcrWord] = Field(default_factory=list)
    # 같은 쪽을 다른 엔진이 읽은 결과(앙상블). 인용문 검증과 마스킹에만 쓰고, 모델에 보내는 텍스트(text·layout)는 이 쪽(기본 엔진)만 쓴다.
    alt_pages: list["OcrPage"] = Field(default_factory=list)

    def layout(self) -> tuple[str, list[tuple[int, int]]]:
        """(전체 텍스트, 단어별 (start,end) 오프셋). 같은 줄은 공백, 줄 사이는 개행으로 잇는다."""
        parts: list[str] = []
        spans: list[tuple[int, int]] = []
        pos, prev_line = 0, None
        for w in self.words:
            if prev_line is not None:
                sep = " " if w.line == prev_line else "\n"
                parts.append(sep)
                pos += len(sep)
            parts.append(w.text)
            spans.append((pos, pos + len(w.text)))
            pos += len(w.text)
            prev_line = w.line
        return "".join(parts), spans

    @property
    def text(self) -> str:
        return self.layout()[0]


class OcrEngine(Protocol):
    name: str

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage: ...


class WindowsOcr:
    name = "windows-ocr-ko"

    def __init__(self, language: str = "ko"):
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine as _Engine
        except ImportError as e:  # pragma: no cover
            raise OcrUnavailable("winrt 패키지가 없습니다: uv sync --extra ocr-windows") from e
        self._engine = _Engine.try_create_from_language(Language(language))
        if self._engine is None:
            raise OcrUnavailable(f"Windows OCR 언어팩({language})이 설치되어 있지 않습니다.")

    async def _read(self, image_path: Path):
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.storage import FileAccessMode, StorageFile

        f = await StorageFile.get_file_from_path_async(str(image_path.resolve()))
        stream = await f.open_async(FileAccessMode.READ)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        return await self._engine.recognize_async(bitmap), bitmap.pixel_width, bitmap.pixel_height

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage:
        result, w, h = asyncio.run(self._read(image_path))
        words: list[OcrWord] = []
        for li, line in enumerate(result.lines):
            for word in line.words:
                r = word.bounding_rect
                words.append(OcrWord(text=word.text, line=li,
                                     bbox=(r.x, r.y, r.x + r.width, r.y + r.height)))
        return OcrPage(doc_id=doc_id, page=page, width=w, height=h, engine=self.name, words=words)


class TesseractOcr:
    name = "tesseract-kor"
    _WINDOWS_DEFAULT = Path("C:/Program Files/Tesseract-OCR/tesseract.exe")

    def __init__(self, lang: str = "kor"):
        try:
            import pytesseract
            cmd = os.environ.get("RK_TESSERACT_CMD")
            if cmd:
                pytesseract.pytesseract.tesseract_cmd = cmd
            elif self._WINDOWS_DEFAULT.exists():
                pytesseract.pytesseract.tesseract_cmd = str(self._WINDOWS_DEFAULT)
            pytesseract.get_tesseract_version()
            tessdata = os.environ.get("RK_TESSDATA")
            local_data = Path(".refundkeeper/tessdata")
            if not tessdata and (local_data / f"{lang}.traineddata").is_file():
                tessdata = str(local_data)
            if tessdata:  # 경로에 공백·따옴표가 있어도 안전하도록 명령행 대신 환경변수로 넘긴다.
                os.environ["TESSDATA_PREFIX"] = str(Path(tessdata).resolve())
            if lang not in pytesseract.get_languages():
                raise OcrUnavailable(f"tesseract 언어 데이터({lang})가 없습니다. RK_TESSDATA 로 폴더를 지정하세요.")
        except OcrUnavailable:
            raise
        except Exception as e:  # pragma: no cover
            raise OcrUnavailable("tesseract 가 설치되어 있지 않습니다.") from e
        self._lang = lang

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage:  # pragma: no cover
        from PIL import Image

        with Image.open(image_path) as img:
            dimensions = img.size
        primary = self._read_layout(image_path, dimensions, doc_id, page, [], self.name)
        try:
            # 단일 텍스트 블록 모드로 자동 레이아웃이 놓친 줄·라벨의 원문 대조를 보완한다.
            block = self._read_layout(image_path, dimensions, doc_id, page, ["--psm", "6"], self.name + "-block")
        except (OSError, subprocess.SubprocessError, ValueError):
            return primary
        if block.text != primary.text:
            primary.alt_pages.append(block)
        return primary

    def _read_layout(self, image_path: Path, dimensions: tuple[int, int], doc_id: str, page: int,
                     config: list[str], engine: str) -> OcrPage:
        import pytesseract

        # stdout TSV를 읽으므로 원본의 별도 임시 복사본과 임시 OCR 텍스트 파일을 만들지 않는다.
        args = [pytesseract.pytesseract.tesseract_cmd, str(image_path), "stdout", "-l", self._lang, *config,
                "-c", "tessedit_create_tsv=1"]
        output = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                check=True, timeout=30).stdout
        words, line_ids = [], {}
        for row in csv.DictReader(StringIO(output), delimiter="\t"):
            t = row["text"] or ""
            if not t.strip():
                continue
            key = (row["block_num"], row["par_num"], row["line_num"])
            li = line_ids.setdefault(key, len(line_ids))
            x, y, w, h = (int(row[field]) for field in ("left", "top", "width", "height"))
            words.append(OcrWord(text=t, line=li, bbox=(x, y, x + w, y + h)))
        return OcrPage(doc_id=doc_id, page=page, width=dimensions[0], height=dimensions[1],
                       engine=engine, words=words)


class PaddleOcr:
    name = "paddleocr-korean"

    def __init__(self, lang: str = "korean"):
        try:
            from paddleocr import PaddleOCR
            self._ocr = PaddleOCR(lang=lang, text_detection_model_name="PP-OCRv5_mobile_det",
                                  text_recognition_model_name="korean_PP-OCRv5_mobile_rec", use_doc_orientation_classify=False,
                                  use_doc_unwarping=False, use_textline_orientation=False,
                                  enable_mkldnn=False, cpu_threads=8,
                                  text_det_limit_side_len=1280, text_det_limit_type="max")  # Paddle 3.x CPU oneDNN 오류 회피
        except Exception as e:  # pragma: no cover
            raise OcrUnavailable(f"PaddleOCR 를 사용할 수 없습니다: {e}") from e

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage:  # pragma: no cover
        from PIL import Image

        with Image.open(image_path) as img:
            width, height = img.size
        res = self._ocr.predict(str(image_path))
        words: list[OcrWord] = []
        for r in res:
            texts, boxes = r["rec_texts"], r["rec_boxes"]
            # 줄 단위 결과를 위에서 아래, 왼쪽에서 오른쪽 순으로 읽는다.
            order = sorted(range(len(texts)), key=lambda i: (round(float(boxes[i][1]) / 10), float(boxes[i][0])))
            for li, i in enumerate(order):
                x0, y0, x1, y1 = (float(v) for v in boxes[i])
                words.append(OcrWord(text=texts[i], line=li, bbox=(x0, y0, x1, y1)))
        return OcrPage(doc_id=doc_id, page=page, width=width, height=height, engine=self.name, words=words)


class EnsembleOcr:
    """기본 엔진이 읽은 쪽에 보조 엔진의 읽기 결과를 alt_pages 로 붙인다.

    왜: OCR 은 엔진마다 오독하는 글자가 달라(Windows OCR 이 '672,000원'을 '67기000원'으로 읽는 쪽에서 Tesseract 는 맞게 읽는 식),
    모델이 이미지에서 맞게 읽은 값도 한 엔진의 오독 때문에 인용문 검증에서 탈락한다(신규 30건 제외 항목 15건 중 13건을 보조 엔진이 찾았다).
    모델에 보내는 텍스트는 기본 엔진 것만 쓰므로 프롬프트와 지문은 보조 엔진 때문에 바뀌지 않는다. 보조 엔진이 실패하면 기본 결과만 쓴다."""

    def __init__(self, primary: OcrEngine, secondary: OcrEngine):
        self._primary, self._secondary = primary, secondary
        self.name = f"{primary.name}+{secondary.name}"

    def read(self, image_path: Path, doc_id: str, page: int) -> OcrPage:
        result = self._primary.read(image_path, doc_id, page)
        try:
            alt = self._secondary.read(image_path, doc_id, page)
        except Exception:  # noqa: BLE001 - 보조 엔진 실패는 기본 결과에 영향을 주지 않는다
            return result
        alternatives = [*result.alt_pages, alt, *alt.alt_pages]
        return result.model_copy(update={"alt_pages": [p.model_copy(update={"alt_pages": []}) for p in alternatives]})


def get_default_ocr() -> OcrEngine:
    """사용 가능한 첫 엔진. 없으면 OcrUnavailable. 다른 엔진도 쓸 수 있으면 보조로 묶는다(RK_OCR_ENSEMBLE=0 이면 끔)."""
    errors = []
    available: list[OcrEngine] = []
    for cls in (WindowsOcr, TesseractOcr):
        try:
            available.append(cls())
        except OcrUnavailable as e:
            errors.append(f"{cls.__name__}: {e}")
    if not available:
        raise OcrUnavailable("; ".join(errors))
    if len(available) > 1 and os.environ.get("RK_OCR_ENSEMBLE", "1") != "0":
        return EnsembleOcr(available[0], available[1])
    return available[0]
