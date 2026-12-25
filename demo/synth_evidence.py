"""가상 증빙 5세트 생성기. 모든 인물·번호·사업자는 가상이다(실제 개인정보 없음).

사용: python demo/synth_evidence.py demo/out
각 세트마다 페이지 PNG 와 truth.json(정답 필드·quote·민감값·기대 플래그)을 만든다.
폰트는 저장소에 포함하지 않는다. 시스템 한글 폰트(Malgun/Nanum)를 찾거나 DEMO_FONT 환경변수로 지정한다.

세트
  (모든 세트에 이용(출입) 내역 visit_log 가 포함되어 first_visit 을 읽을 수 있다)
  set1_normal          : 계약서 2쪽(반환 조항 없음) + 영수증 + 해지 요청서. 서로 일치.
  set2_no_receipt      : 계약서 2쪽 + 해지 요청서. 영수증 없음 → 결제액 증빙 누락.
  set3_amount_conflict : 계약서(할인가 300,000원) vs 영수증(270,000원) 충돌.
  set4_refund_clause   : 중도해지·환불 조항이 있는 계약서 3쪽 + 영수증 + 해지 요청서.
  set5_full_no_clause  : 반환 조항이 없는 계약서 4쪽 전체(쪽수 표기 n/4) + 영수증 + 해지 요청서.
"""
import json
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1240, 1754
FONT_CANDIDATES = [
    os.environ.get("DEMO_FONT", ""),
    "C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
]

DISCLAIMER = "※ 공모전 시연용 가상 문서입니다. 실존 인물·사업자와 무관합니다."
REFUND_CLAUSE = [
    "제5조(중도해지 및 환불)",
    "회원이 중도해지하는 경우 사업자는 이용료에서 정상가 기준 이용일수 비례금액과",
    "위약금을 공제한 금액을 환불한다.",
]
FIXED_REFUND = "회원 사정으로 중도해지 시 반환금액은 150,000원으로 한다."
FILLER = [
    ["제3조(시설 이용)", "운영시간은 평일 06:00부터 23:00까지이며 일요일은 18:00에 종료한다.", "락커는 당일 이용 후 비워야 한다."],
    ["제4조(이용 수칙)", "운동복과 실내 전용 신발을 착용해야 한다.", "기구 사용 후에는 소독 티슈로 닦는다."],
    ["제6조(안전)", "회원은 건강 이상이 있을 경우 즉시 직원에게 알려야 한다.", "응급 상황에는 시설 안내 절차를 따른다."],
    ["제7조(개인정보)", "회원의 개인정보는 회원 관리 목적으로만 사용한다.", "동의 여부는 서명란에 표시한다."],
]


class FontNotFound(RuntimeError):
    pass


def find_font() -> str:
    for p in FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    raise FontNotFound("한글 폰트를 찾지 못했습니다. DEMO_FONT 환경변수로 .ttf 경로를 지정하세요.")


def render_page(lines: list[str], path: Path, font_path: str) -> None:
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    title_font, body = ImageFont.truetype(font_path, 52), ImageFont.truetype(font_path, 34)
    y = 110
    for i, line in enumerate(lines):
        f = title_font if i == 0 else body
        d.text((90, y), line, fill="black", font=f)
        y += 90 if i == 0 else 62
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)


CHAT_BG, CHAT_OWN, CHAT_OTHER = (178, 199, 217), (254, 229, 0), (255, 255, 255)


def _chat_parse(line: str) -> tuple[str, bool, str]:
    """채팅 줄 문법: `[시간 | ][> ]본문`. 시간은 말풍선 옆에 표시하고, `> ` 는 내가 보낸(오른쪽) 말풍선."""
    time_text = ""
    head, sep, rest = line.partition(" | ")
    if sep and len(head) <= 8:
        time_text, line = head, rest
    own = line.startswith("> ")
    return time_text, own, line[2:] if own else line


def _chat_wrap(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    out, cur = [], ""
    for ch in text:
        if cur and font.getlength(cur + ch) > max_w:
            out.append(cur)
            cur = ch.lstrip()
        else:
            cur += ch
    return out + [cur] if cur else out or [""]


def render_chat_page(lines: list[str], path: Path, font_path: str) -> None:
    """카카오톡 캡처형 채팅 화면(가상). 첫 줄은 대화방 제목, 나머지는 한 줄이 말풍선 하나.

    '회원명:' 같은 라벨 없이 이름·시간이 말풍선 본문과 시간 표시에 섞여 나오는 형태를 흉내 낸다.
    한계: 실제 카카오톡 UI 의 아바타·읽음 표시·이모지 글리프는 재현하지 않는다(ㅠㅠ·^^ 같은 문자 이모티콘만).
    """
    img = Image.new("RGB", (W, H), CHAT_BG)
    d = ImageDraw.Draw(img)
    title_font, body, small = (ImageFont.truetype(font_path, n) for n in (40, 32, 24))
    d.rectangle((0, 0, W, 130), fill=(160, 180, 200))
    d.text((60, 45), lines[0] if lines else "", fill="black", font=title_font)
    y, pad, max_w = 170, 22, 700
    for line in lines[1:]:
        time_text, own, text = _chat_parse(line)
        rows = _chat_wrap(text, body, max_w)
        w = max(int(body.getlength(r)) for r in rows) + 2 * pad
        h = len(rows) * 46 + 2 * pad - 8
        x0 = W - 60 - w if own else 60
        d.rounded_rectangle((x0, y, x0 + w, y + h), radius=22, fill=CHAT_OWN if own else CHAT_OTHER)
        for i, r in enumerate(rows):
            d.text((x0 + pad, y + pad - 4 + i * 46), r, fill="black", font=body)
        if time_text:
            tw = int(small.getlength(time_text))
            tx = x0 - tw - 14 if own else x0 + w + 14
            d.text((tx, y + h - 34), time_text, fill=(70, 70, 70), font=small)
        y += h + 26
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)


def contract_pages(n_pages: int, refund_clause: bool, price: str = "300,000원") -> list[list[str]]:
    p1 = ["가상헬스 회원권 이용계약서", DISCLAIMER, "",
          "사업자: 가상헬스 주식회사", "성명: 홍가상", "연락처: 010-0000-1234", "주민등록번호: 000101-3000000",
          "계약일: 2026년 1월 2일", "이용기간: 2026년 1월 5일 ~ 2026년 4월 4일", "총 이용일수: 90일",
          "정상가: 360,000원", f"할인가: {price}"]
    fee_article = ["제2조(요금)"] + (REFUND_CLAUSE if refund_clause else ["이용료는 계약일에 일시불로 납부한다."])
    later = [fee_article] + [list(x) for x in FILLER]
    pages = [p1]
    for k in range(2, n_pages + 1):
        pages.append(later[k - 2] if k - 2 < len(later) else ["부칙", "이 계약은 서명일부터 효력이 있다."])
    out = []
    for k, body in enumerate(pages, start=1):
        lines = list(body) + [""]
        if k == n_pages:
            lines.append("서명: ________ (가상)")
        lines.append(f"- {k} / {n_pages} 쪽 -")
        out.append(lines)
    return out


def receipt_page(amount: str) -> list[str]:
    return ["가상헬스 영수증", DISCLAIMER, "", "결제일: 2026년 1월 2일", "결제수단: 신용카드",
            "카드번호: 0000-0000-0000-1234", f"결제금액: {amount}", "승인번호: 00000000"]


def notice_page() -> list[str]:
    return ["회원권 해지 요청서", DISCLAIMER, "", "성명: 홍가상", "수신 번호: 010-0000-5678",
            "해지 요청일시: 2026년 2월 10일 14:30", "전송방법: 문자메시지 전송 (화면 캡처 첨부)"]


def visit_log_page() -> list[str]:
    return ["가상헬스 이용(출입) 내역", DISCLAIMER, "", "회원명: 홍가상",
            "최초 출입일: 2026년 1월 5일", "최근 출입일: 2026년 1월 29일"]


def pt_contract_pages(n_pages: int = 2) -> list[list[str]]:
    p1 = ["가상헬스 PT 이용계약서", DISCLAIMER, "",
          "사업자: 가상헬스 주식회사", "성명: 홍가상", "연락처: 010-0000-1234",
          "계약일: 2026년 1월 2일", "이용(유효)기간: 2026년 1월 5일 ~ 2026년 6월 30일", "총 이용횟수: 20회",
          "정상가: 400,000원", "할인가: 300,000원"]
    pages = [p1, ["제2조(요금)", "이용료는 계약일에 일시불로 납부한다.", "PT 수업은 1회 50분이다."]][:n_pages]
    out = []
    for k, body in enumerate(pages, start=1):
        lines = list(body) + [""]
        if k == len(pages):
            lines.append("서명: ________ (가상)")
        lines.append(f"- {k} / {len(pages)} 쪽 -")
        out.append(lines)
    return out


def pt_log_page() -> list[str]:
    return ["가상헬스 PT 이용 내역", DISCLAIMER, "", "회원명: 홍가상",
            "최초 이용일: 2026년 1월 5일", "이용 완료 횟수: 5회"]


def seller_reply_page(formula: bool) -> list[str]:
    lines = ["가상헬스 회원 안내문", DISCLAIMER, "", "회원명: 홍가상",
             "귀하의 해지 요청은 2026년 2월 11일 09:30 접수되었습니다.",
             "환급 안내 금액: 122,000원", "[공제 내역]",
             "정상가 기준 이용료(37일): 148,000원", "위약금(10%): 30,000원"]
    if formula:
        lines.append("산정 방식: 결제금액 - 정상가 기준 이용료 - 위약금")
    return lines



SPECS = {
    # kind: term(기간제) | pt(횟수제). 기본 5세트는 기간제다.
    "set1_normal": dict(kind="term", pages=2, clause=False, receipt="300,000원"),
    "set2_no_receipt": dict(kind="term", pages=2, clause=False, receipt=None),
    "set3_amount_conflict": dict(kind="term", pages=2, clause=False, receipt="270,000원"),
    "set4_refund_clause": dict(kind="term", pages=3, clause=True, receipt="300,000원"),
    "set5_full_no_clause": dict(kind="term", pages=4, clause=False, receipt="300,000원"),
    # 시연·M4 용: 사업자 답변(해지 접수 확인·환급 안내액·공제 내역) 포함
    "set6_pt_sessions": dict(kind="pt", pages=2, clause=False, receipt="300,000원"),
    "set7_demo_vendor": dict(kind="term", pages=2, clause=False, receipt="300,000원", seller_reply=True),
    "set7b_demo_vendor_formula": dict(kind="term", pages=2, clause=False, receipt="300,000원", seller_reply=True,
                                      vendor_formula=True),
    # 실제 모델 시연용 신규 가상 증빙(서식·이름·날짜가 set7 과 다름, 산식 숫자는 같음). 대역 시연 목록에는 넣지 않는다.
    "set12_real_demo_vendor": dict(kind="real_demo", pages=2, clause=False, receipt="300,000원"),
    "set8_fixed_contract": dict(kind="term", pages=3, clause=True, receipt="300,000원", fixed_refund=True),
}


def _field(name, value, doc, page, quote):
    return {name: {"value": value, "doc_id": doc, "page": page, "quote": quote}}


def doc_lines(name: str) -> dict[str, tuple[str, list[list[str]]]]:
    """폰트 없이 얻는 문서별 (kind, 페이지별 줄 목록). 렌더링과 가짜 OCR 이 같은 텍스트를 쓴다."""
    spec = SPECS[name]
    if spec["kind"] == "real_demo":
        from demo import real_demo_pages
        return real_demo_pages.doc_lines()
    if spec["kind"] == "pt":
        docs = {"contract": ("contract", pt_contract_pages(spec["pages"]))}
    else:
        docs = {"contract": ("contract", contract_pages(spec["pages"], spec["clause"]))}
        if spec.get("fixed_refund"):
            docs["contract"][1][1][2:4] = [FIXED_REFUND]
    if spec["receipt"]:
        docs["receipt"] = ("receipt", [receipt_page(spec["receipt"])])
    docs["notice"] = ("termination_notice", [notice_page()])
    docs["visit_log"] = ("other", [pt_log_page() if spec["kind"] == "pt" else visit_log_page()])
    if spec.get("seller_reply"):
        docs["seller_reply"] = ("seller_reply", [seller_reply_page(bool(spec.get("vendor_formula")))])
    return docs


def truth_for(name: str, paths: dict[str, list[str]]) -> dict:
    spec = SPECS[name]
    docs = [{"doc_id": d, "kind": k, "pages": paths[d]} for d, (k, _) in doc_lines(name).items()]
    if spec["kind"] == "real_demo":
        from demo import real_demo_pages
        return real_demo_pages.truth(name, paths)
    fields, extra = {}, []
    common = [_field("termination_requested_at", "2026-02-10 14:30", "notice", 1, "2026년 2월 10일 14:30"),
              _field("termination_proof", "문자메시지 전송", "notice", 1, "문자메시지 전송"),
              _field("first_visit", "2026-01-05", "visit_log", 1, "2026년 1월 5일")]
    if spec["kind"] == "pt":
        specific = [_field("list_price", "400000", "contract", 1, "400,000원"),
                    _field("discounted_price", "300000", "contract", 1, "300,000원"),
                    _field("contract_start", "2026-01-05", "contract", 1, "2026년 1월 5일"),
                    _field("contract_end", "2026-06-30", "contract", 1, "2026년 6월 30일"),
                    _field("contract_sessions", "20", "contract", 1, "20회"),
                    _field("used_sessions", "5", "visit_log", 1, "5회")]
    else:
        specific = [_field("list_price", "360000", "contract", 1, "360,000원"),
                    _field("discounted_price", "300000", "contract", 1, "300,000원"),
                    _field("contract_start", "2026-01-05", "contract", 1, "2026년 1월 5일"),
                    _field("contract_days", "90", "contract", 1, "90일")]
    for f in common + specific:
        fields.update(f)
    if spec["receipt"]:
        fields.update(_field("paid_amount", spec["receipt"].replace(",", "").replace("원", ""),
                             "receipt", 1, spec["receipt"]))
    if spec.get("fixed_refund"):
        fields.update(_field("contract_refund_text", FIXED_REFUND, "contract", 2, FIXED_REFUND))
    if spec.get("seller_reply"):
        fields.update(_field("termination_arrived_at", "2026-02-11 09:30", "seller_reply", 1, "2026년 2월 11일 09:30"))
        fields.update(_field("vendor_refund_amount", "122000", "seller_reply", 1, "122,000원"))
        extra += [{"field": "vendor_deduction_item", "value": "정상가 기준 이용료(37일)|148000",
                   "doc_id": "seller_reply", "page": 1, "quote": "정상가 기준 이용료(37일): 148,000원"},
                  {"field": "vendor_deduction_item", "value": "위약금(10%)|30000",
                   "doc_id": "seller_reply", "page": 1, "quote": "위약금(10%): 30,000원"}]
        if spec.get("vendor_formula"):
            fields.update(_field("vendor_formula_text", "결제금액 - 정상가 기준 이용료 - 위약금", "seller_reply", 1,
                                 "결제금액 - 정상가 기준 이용료 - 위약금"))
    return {
        "set": name, "docs": docs, "fields": fields, "extra_items": extra,
        "sensitive": ["홍가상", "010-0000-1234", "010-0000-5678", "000101-3000000", "0000-0000-0000-1234"],
        "expect": {"refund_clause": spec["clause"], "declared_total_pages": spec["pages"],
                   "receipt_present": bool(spec["receipt"]),
                   "amount_conflict": bool(spec["receipt"]) and spec["receipt"] != "300,000원"},
    }


def build_set(name: str, outdir: Path, font_path: str | None = None) -> dict:
    """한글 폰트로 실제 페이지 이미지를 렌더링한다(진짜 OCR 용)."""
    font_path = font_path or find_font()
    d = outdir / name
    paths: dict[str, list[str]] = {}
    for doc_id, (_, pages) in doc_lines(name).items():
        paths[doc_id] = []
        for i, lines in enumerate(pages, start=1):
            p = d / f"{doc_id}_p{i}.png"
            render_page(lines, p, font_path)
            paths[doc_id].append(str(p))
    truth = truth_for(name, paths)
    (d / "truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    return truth


def build_set_blank(name: str, outdir: Path) -> tuple[dict, dict[str, list[str]]]:
    """폰트·OCR 없이 쓰는 빈 PNG 와 (이미지 경로 → 줄 목록) 매핑. 가짜 OCR 기반 e2e 테스트용."""
    d = outdir / name
    paths: dict[str, list[str]] = {}
    lines_by_path: dict[str, list[str]] = {}
    for doc_id, (_, pages) in doc_lines(name).items():
        paths[doc_id] = []
        for i, lines in enumerate(pages, start=1):
            p = d / f"{doc_id}_p{i}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (W, H), "white").save(p)
            paths[doc_id].append(str(p))
            lines_by_path[str(p)] = lines
    return truth_for(name, paths), lines_by_path


SET_NAMES = ["set1_normal", "set2_no_receipt", "set3_amount_conflict", "set4_refund_clause", "set5_full_no_clause"]
EXTRA_SET_NAMES = ["set6_pt_sessions", "set7_demo_vendor", "set7b_demo_vendor_formula", "set8_fixed_contract"]


def build_all(outdir: Path) -> dict[str, dict]:
    font = find_font()
    return {n: build_set(n, outdir, font) for n in SET_NAMES + EXTRA_SET_NAMES}


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo/out")
    for n, t in build_all(out).items():
        print(n, "->", [x["doc_id"] for x in t["docs"]])
