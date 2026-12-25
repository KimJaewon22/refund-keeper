"""테스트 공용 도우미."""
from refundkeeper.extract.ocr import OcrPage, OcrWord


def make_page(lines: list[str], doc_id="d", page=1) -> OcrPage:
    """줄마다 단어 단위로 쪼개 가짜 bbox 를 붙인다."""
    words = []
    for li, line in enumerate(lines):
        x = 10.0
        for tok in line.split():
            words.append(OcrWord(text=tok, line=li, bbox=(x, 10 + li * 30.0, x + 10 * len(tok), 30 + li * 30.0)))
            x += 10 * len(tok) + 8
    return OcrPage(doc_id=doc_id, page=page, width=1000, height=1000, engine="fake", words=words)


class FakeOcr:
    """가짜 OCR: 이미지 경로 → 미리 정한 줄 목록. 호출 기록을 남겨 '재개 시 재실행' 여부를 검증한다."""
    name = "fake-ocr"

    def __init__(self, lines_by_path: dict[str, list[str]]):
        self.lines = lines_by_path
        self.calls: list[tuple[str, int]] = []

    def read(self, image_path, doc_id, page):
        self.calls.append((doc_id, page))
        return make_page(self.lines[str(image_path)], doc_id, page)


class TruthVlm:
    """테스트 대역: 정답(truth) 중 '지금 받은 문서'에 해당하는 필드만 돌려준다. 추출 성능을 보여주지 않는다."""
    name = "truth-test-double"

    def __init__(self, truth: dict):
        self.fields = truth["fields"]
        self.extra = truth.get("extra_items", [])
        self.calls: list[dict] = []

    def extract(self, masked_images, masked_text, doc_kinds):
        from refundkeeper.extract.vlm import RawExtraction, RawItem
        self.calls.append({"docs": sorted(doc_kinds), "images": [str(p) for p in masked_images], "text": masked_text})
        items = [RawItem(field=k, value=v["value"], doc_id=v["doc_id"], page=v["page"], quote=v["quote"])
                 for k, v in self.fields.items() if v["doc_id"] in doc_kinds]
        items += [RawItem(**e) for e in self.extra if e["doc_id"] in doc_kinds]
        return RawExtraction(items=items, model=self.name)
