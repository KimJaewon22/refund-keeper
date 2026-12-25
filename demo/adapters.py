"""가상 문서 시연 대역. 실제 OCR/VLM 추출 성능 측정에는 쓰지 않는다."""
import re
from collections.abc import Iterable
from pathlib import Path
from threading import Lock

from PIL import ImageFont

from demo import synth_evidence as synth
from refundkeeper.extract.ocr import OcrPage, OcrWord
from refundkeeper.extract.pipeline import DocInput
from refundkeeper.extract.vlm import RawExtraction, RawItem

SCENARIOS = {"vendor": "set7_demo_vendor", "vendor_explicit": "set7b_demo_vendor_formula",
             "contract": "set8_fixed_contract", "pt": "set6_pt_sessions"}


def _file_stamps(paths: Iterable[Path]) -> dict[Path, tuple[int, int, int]] | None:
    stamps = {}
    try:
        for path in paths:
            info = path.stat()
            stamps[path] = (info.st_size, info.st_mtime_ns, info.st_ino)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return stamps


class DemoEvidence:
    name = "synthetic-demo"

    def __init__(self, directory: Path):
        self.directory = directory
        self._prepared: dict[str, tuple[list[DocInput], dict[Path, tuple[int, int, int]]]] = {}
        self._prepare_lock = Lock()

    def prepare(self, scenario: str) -> list[DocInput]:
        name = SCENARIOS[scenario]
        with self._prepare_lock:
            # 사건별 입력 목록과 마스킹본은 고정된 가상 원본 캐시와 별도로 관리한다.
            cached = self._prepared.get(name)
            if cached is None or _file_stamps(cached[1]) != cached[1]:
                # 프로세스를 재시작하거나 원본이 바뀌면 새로 만든다. 실패한 생성은 캐시에 넣지 않는다.
                self._prepared.pop(name, None)
                truth = synth.build_set(name, self.directory)
                docs = [DocInput.model_validate(doc) for doc in truth["docs"]]
                paths = [self.directory / name / "truth.json", *(page for doc in docs for page in doc.pages)]
                stamps = _file_stamps(paths)
                if stamps is not None:
                    self._prepared[name] = docs, stamps
            else:
                docs, _ = cached
            return [doc.model_copy(deep=True) for doc in docs]

    def read(self, image_path, doc_id, page):
        _, pages = synth.doc_lines(image_path.parent.name)[doc_id]
        words = []
        y = 110
        font_path = synth.find_font()
        for index, line in enumerate(pages[page - 1]):
            font = ImageFont.truetype(font_path, 34 if index else 52)
            for match in re.finditer(r"\S+", line):
                x = 90 + font.getlength(line[:match.start()])
                bounds = font.getbbox(match[0], stroke_width=2)
                words.append(OcrWord(text=match[0], line=index,
                                     bbox=(x + bounds[0], y + bounds[1], x + bounds[2], y + bounds[3])))
            y += 62 if index else 90
        return OcrPage(doc_id=doc_id, page=page, engine=self.name, width=synth.W, height=synth.H, words=words)

    def extract(self, masked_images, masked_text, doc_kinds):
        # API 요청은 단일 잠금 아래에서 처리한다. 시나리오별 대역은 서로 다른 작업 폴더를 사용한다.
        scenario = Path(masked_images[0]).parents[2].name
        name = SCENARIOS[scenario]
        truth = synth.truth_for(name, dict.fromkeys(synth.doc_lines(name), []))
        items = [RawItem(field=name, **values) for name, values in truth["fields"].items()
                 if values["doc_id"] in doc_kinds]
        items.extend(RawItem.model_validate(item) for item in truth["extra_items"] if item["doc_id"] in doc_kinds)
        return RawExtraction(items=items, model=self.name)
