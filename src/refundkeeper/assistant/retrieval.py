"""등록된 법령 원문 및 판본 메타데이터를 사용하는 로컬 근거 검색.

후보 검색은 한글 2글자·영숫자 토큰 BM25 순위와 낱말 목록(동의어) 순위를 순위 결합(RRF)한다. 표준 라이브러리만 쓴다.
후보는 답이 아니다. 답으로 쓸지는 충분성 판정(rag.py)이 정하고, 모델이 없으면 '관련 가능성'으로만 보여 준다.
"""
import math
import re
from collections import Counter
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel

from refundkeeper.rules.registry import SOURCES_DIR, get_registry


class SourceHit(BaseModel):
    section: str
    rule_id: str
    version: str
    source_url: str
    excerpt: str
    kind: Literal["original", "registry", "reference"]
    source_id: str = ""                  # 안정된 조각 ID (rule_id:조문)
    effective_from: str | None = None    # 확인하지 못했으면 None
    industry: Literal["gym", "academy", "common"] = "gym"
    purpose: Literal["계산 근거", "절차 안내", "참고"] = "참고"
    note: str = ""                       # 원문을 그대로 옮기지 않은 조각 등의 표시


def terms(question: str) -> str:
    return re.sub(r"[^가-힣a-z0-9]", "", question.casefold())


# 검색어만 보강한다. 답변 문장은 원문 또는 등록된 적용 요건에서 가져온다.
TOPICS = {
    "비고 1 이용개시일": ("이용개시일", "첫방문", "첫이용", "처음이용", "첫날", "첫수업", "개시기준"),
    "비고 2 이용료": ("이용료", "실결제", "결제액", "납부금", "보증금", "가입비", "등록비", "입회금", "부대시설", "정상가"),
    "별표 가목 환급 기준": ("가목", "개인사정", "본인사정", "별표3의2", "환급공식", "환불공식", "환급산식",
                       "위약금", "기간제", "횟수제", "이용일수", "이용횟수", "pt"),
    "별표 나목 환급 기준": ("나목", "폐업", "휴업", "영업계속불가", "문닫"),
    "적용 요건 기록": ("일년", "1년", "한해", "12개월", "필라테스", "요가", "적용조건", "적용요건", "법령판본", "약정"),
    "계속거래 고시 참고": ("계속거래", "사업권유거래", "20199", "공급단위", "고시"),
}

# 법·시행령·고시 원문 조각의 검색어. 조문에 실제로 나오는 낱말에서 정했다(평가 질문을 보고 맞추지 않는다).
# 너무 흔한 낱말(회원, 환불 등)은 다른 조각의 정답을 밀어내므로 넣지 않는다.
TOPICS.update({
    "법 제2조 제4·5호 회원·일반이용자 정의": ("일반이용자", "회원의정의", "회원이란", "1년이상", "1년미만", "일년이상", "일년미만",
                                 "1년넘", "1년초과", "12개월이상", "12개월미만", "장기회원"),
    "법 제22조 제1항 이용료 반환": ("체육시설업자의준수", "준수사항", "약정하지", "약정한사항", "이용약관", "반환사유",
                            "이용료반환", "본인의사정", "법제22조", "제22조", "반환금액에관하여"),
    "법 제29조 제3·4항 휴업·폐업 통지": ("14일전", "예정일", "휴업통지", "폐업통지", "폐업예정", "휴업예정", "미리지급", "통지에갈음", "휴업또는폐업"),
    "법 부칙 제3조 적용례(2016.2.3.)": ("적용례", "약정한경우부터", "법시행후", "2016년2월3일", "부칙", "개정규정"),
    "시행령 제21조의3 반환 기한·지연이자": ("3영업일", "영업일", "지연이자", "반환기한", "연100분의15", "15%", "연15", "지연기간", "반환지연",
                                  "제21조의3", "교습비"),
    "고시 제1조 목적": ("고시의목적", "산정기준을정", "방문판매등에관한법률", "방문판매법", "계속거래업자"),
    "고시 제2조 정의": ("총계약대금", "단위대금", "부가상품", "위약금이란", "위약금의정의", "단위란", "손해배상액의예정", "위약벌"),
    "고시 제3조 적용 범위": ("적용업종", "적용범위", "체력단련장", "종합체육시설", "헬스피트니스", "피트니스업", "청약철회", "학습지", "국내결혼중개",
                       "이러닝", "미용업"),
    "고시 제4조 위약금 청구 기준": ("위약금청구", "귀책사유", "위약금상한", "위약금은별표", "별표의금액", "위약금을초과", "입증책임"),
    "고시 제5조 환급 기준": ("도달한시점", "도달시점", "의사표시", "환급을청구", "계약대금", "직접이용하지", "이용하지않았", "공급이있었던", "보증금전액"),
    "고시 제6조 부가상품등의 반환": ("부가상품등", "사은품반환", "경품반환", "가치에상당", "서면확인"),
    "고시 부칙 경과조치": ("체결된계약", "경과조치", "시행일이후", "2019년11월", "고시시행"),
})

TOPICS.update({
    "할부거래법 제16조(소비자의 항변권)": ("항변", "할부금", "지급거절", "지급을거절", "할부거래업자", "신용제공자"),
    "할부거래법 시행령 제11조(소비자의 항변권 제한)": ("항변권제한", "할부가격", "10만원", "20만원"),
    "소비자기본법 제16조(소비자분쟁의 해결) 제2항·제3항": ("소비자분쟁해결기준", "분쟁해결기준"),
    "소비자기본법 제55조(피해구제의 신청 등)": ("피해구제", "한국소비자원"),
    "소비자기본법 제57조(합의권고)": ("합의권고", "합의를권"),
    "소비자기본법 제58조(처리기간)": ("처리기간",),
    "소비자기본법 제67조(분쟁조정의 효력 등)": ("분쟁조정", "조정결과", "조정의효력"),
    "방문판매법 제2조(정의) 제10호": ("계속거래란", "계속거래의정의", "계속거래가"),
    "방문판매법 제4조(다른 법률과의 관계) 제3항": ("다른법률과의관계",),
    "방문판매법 제31조(계약의 해지)": ("계약해지", "중도해지", "언제든지"),
    "방문판매법 제32조(계약 해지 또는 해제의 효과와 위약금 등)": ("해지의효과", "지연배상", "과다위약금"),
    "별표 4 제1호 격리": ("격리",),
    "별표 4 제2호 등록말소·교습 불가": ("등록말소", "교습정지", "교습을할수없"),
    "별표 4 제3호 가목 본인 포기·1개월 이내": ("수강포기", "1개월이내", "3분의1", "1/3", "교습비"),
    "별표 4 제3호 가목 본인 포기·독서실": ("독서실",),
    "별표 4 제3호 나목 본인 포기·1개월 초과": ("1개월초과", "여러달", "나머지월"),
    "별표 4 비고 1 교습시간 기준": ("총교습시간", "경과된교습시간"),
    "별표 4 비고 2 원격교습": ("원격교습", "인터넷강의", "온라인강의"),
    "할부거래법 제8조(청약의 철회)": ("청약의철회", "할부철회", "할부계약철회"),
    "할부거래법 제9조(간접할부계약에서의 청약의 철회 통보)": ("철회통보", "철회서면"),
    "할부거래법 시행령 제6조(소비자가 청약의 철회를 할 수 없는 경우)": ("철회할수없", "철회못", "철회불가", "철회제외"),
})

# 구어체를 검색 후보에 추가한다. 증빙의 원문이나 사실 필드는 이 사전으로 수정하지 않는다.
QUERY_ALIASES = {
    "비고 1 이용개시일": ("운동처음간날", "처음간날", "첫피티", "등록만하고안갔", "운동안갔", "처음출석"),
    "비고 2 이용료": ("락커비", "사물함값", "가입할때낸돈", "등록할때낸돈", "처음낸돈", "실제로낸돈", "맡겨둔돈"),
    "별표 가목 환급 기준": ("사정이생겨", "개인일로", "제가그만", "남은기간계산", "몇번이나썼"),
    "별표 나목 환급 기준": ("영업을접", "장사를접", "아예닫", "폐점", "운영을중단", "문을닫", "가게가없어"),
    "적용 요건 기록": ("계약서에정해", "약관에적혀", "열두달", "일년짜리", "1년짜리", "환불조항"),
    "계속거래 고시 참고": ("공정위고시", "중간에그만두는계속계약", "계속이용계약"),
    "할부거래법 제16조(소비자의 항변권)": ("남은할부", "할부를안", "할부금못", "카드값안", "할부로결제"),
    "할부거래법 시행령 제11조(소비자의 항변권 제한)": ("결제금액이얼마이상", "얼마이상이어야"),
    "소비자기본법 제55조(피해구제의 신청 등)": ("소비자원에신청", "구제신청", "소비자원에접수"),
    "소비자기본법 제58조(처리기간)": ("처리하는데며칠", "얼마나걸", "며칠걸"),
    "소비자기본법 제67조(분쟁조정의 효력 등)": ("조정안", "답을안하면", "수락"),
    "방문판매법 제31조(계약의 해지)": ("중간에해지", "도중에해지", "해지할수있"),
    "방문판매법 제32조(계약 해지 또는 해제의 효과와 위약금 등)": ("많이낸돈", "차액"),
    "별표 4 제3호 가목 본인 포기·1개월 이내": ("절반넘", "반이상들", "한달짜리", "시작전에취소"),
    "별표 4 제3호 나목 본인 포기·1개월 초과": ("석달치", "몇달치", "한꺼번에"),
    "별표 4 비고 1 교습시간 기준": ("몇시간들었", "무엇을기준"),
    "별표 4 비고 2 원격교습": ("인강", "녹화강의"),
    "법 제22조 제1항 이용료 반환": ("환불규정", "규정이없"),
    "법 제29조 제3·4항 휴업·폐업 통지": ("미리알려", "알려줘야"),
    "고시 제5조 환급 기준": ("안나간날", "이용한걸로"),
    "고시 제6조 부가상품등의 반환": ("사은품", "경품"),
}
# 위에서 다시 적은 조각은 기존 목록에 더한다(앞의 낱말을 지우지 않는다).
MORE_ALIASES = {
    "별표 가목 환급 기준": ("제사정으로", "내사정으로"),
    "소비자기본법 제55조(피해구제의 신청 등)": ("어디에신고", "어디신고", "신고해"),
    "시행령 제21조의3 반환 기한·지연이자": ("환불기한", "돌려줘야하는기한", "환불해줘야하는기한", "규정이없"),
}
for _section, _words in MORE_ALIASES.items():
    QUERY_ALIASES[_section] = QUERY_ALIASES.get(_section, ()) + _words


# 조각별 안정 ID와 용도. 업종은 rule_id 로 정한다.
SOURCE_IDS = {
    "비고 1 이용개시일": "note1", "비고 2 이용료": "note2", "별표 가목 환급 기준": "ga", "별표 나목 환급 기준": "na",
    "적용 요건 기록": "conditions", "계속거래 고시 참고": "summary",
    "법 제2조 제4·5호 회원·일반이용자 정의": "art2", "법 제22조 제1항 이용료 반환": "art22",
    "법 제29조 제3·4항 휴업·폐업 통지": "art29", "법 부칙 제3조 적용례(2016.2.3.)": "addenda3",
    "시행령 제21조의3 반환 기한·지연이자": "art21-3", "고시 부칙 경과조치": "addenda",
    "별표 4 제1호 격리": "item1", "별표 4 제2호 등록말소·교습 불가": "item2",
    "별표 4 제3호 가목 본인 포기·1개월 이내": "item3-ga", "별표 4 제3호 가목 본인 포기·독서실": "item3-ga-studyroom",
    "별표 4 제3호 나목 본인 포기·1개월 초과": "item3-na", "별표 4 비고 1 교습시간 기준": "note1",
    "별표 4 비고 2 원격교습": "note2",
}
ACADEMY_RULES = {"hagwon_decree_annex4", "hagwon_decree"}
GYM_RULES = {"gym_annex3_2", "sports_facility_act", "sports_facility_decree", "continued_transaction_notice"}
CALCULATION = {"gym_annex3_2", "hagwon_decree_annex4"}
PROCEDURE = {"installment_transactions_act", "installment_transactions_decree", "consumer_framework_act",
             "sports_facility_decree", "hagwon_decree"}
# 새 법령: 조문 화면에서 옮긴 발췌. 앞에 붙는 법 이름과 구역 머리말이 검색 조각 이름이다.
LAW_PREFIX = (("installment_transactions_act", "할부거래법"), ("installment_transactions_decree", "할부거래법 시행령"),
              ("consumer_framework_act", "소비자기본법"), ("door_to_door_sales_act", "방문판매법"))
ACADEMY_CHUNKS = "search/hagwon_decree_annex4_chunks.txt"


def _meta(section: str, rule_id: str, version: str) -> dict:
    article = re.search(r"제(\d+)조(?:의(\d+))?", section)
    slug = SOURCE_IDS.get(section) or (
        "art" + article.group(1) + (f"-{article.group(2)}" if article.group(2) else "") if article
        else re.sub(r"[^가-힣0-9a-z]+", "-", section.casefold()).strip("-"))
    registry_date = get_registry().get(rule_id, version).effective_from
    return {"source_id": f"{rule_id}:{slug}", "effective_from": registry_date.isoformat() if registry_date else None,
            "industry": "academy" if rule_id in ACADEMY_RULES else "gym" if rule_id in GYM_RULES else "common",
            "purpose": "계산 근거" if rule_id in CALCULATION else "절차 안내" if rule_id in PROCEDURE else "참고"}


def _hit(section: str, rule_id: str, version: str, url: str, excerpt: str, kind: str, note: str = "") -> SourceHit:
    return SourceHit(section=section, rule_id=rule_id, version=version, source_url=url, excerpt=excerpt, kind=kind,
                     note=note, **_meta(section, rule_id, version))


def _law_hits(registry) -> list[SourceHit]:
    hits = []
    for rule_id, prefix in LAW_PREFIX:
        source = registry.latest(rule_id)
        blocks = read_blocks((SOURCES_DIR / source.original_text_file).read_text(encoding="utf-8"))
        # 한 파일에 여러 조를 담으면 조마다 자기 조문 주소를 건다.
        hits.extend(_hit(f"{prefix} {head}", rule_id, source.version,
                         re.sub(r"/제\d+조(?:의\d+)?$", "/" + head.split("(")[0], source.source_url), body, "original")
                    for head, body in blocks.items())
    return hits


def _academy_hits(registry) -> list[SourceHit]:
    source = registry.latest("hagwon_decree_annex4")
    blocks = read_blocks((SOURCES_DIR / ACADEMY_CHUNKS).read_text(encoding="utf-8"))
    hits = [_hit(head, source.rule_id, source.version, source.source_url, body, "original",
                 "원문 표의 칸을 반환사유별 문장 순서로 옮긴 조각") for head, body in blocks.items()]
    decree = registry.latest("hagwon_decree")
    text = (SOURCES_DIR / decree.original_text_file).read_text(encoding="utf-8")
    hits += [_hit("학원법 시행령 제18조 반환사유·반환 기한", decree.rule_id, decree.version, decree.source_url, body, "original")
             for body in read_blocks(text).values()]
    return hits


@lru_cache(maxsize=8)
def corpus(version: str, industry: str = "gym") -> tuple[SourceHit, ...]:
    """업종과 판본으로 먼저 거른 검색 대상. version 은 사건에 적용한 계산 규칙의 판본이다.

    법·시행령·절차 법령은 현행 판본 사건에만 낸다(구판본 사건에 현행 조문을 근거로 내지 않는다).
    """
    registry = get_registry()
    if industry == "academy":
        if version != registry.latest("hagwon_decree_annex4").version:
            return ()
        # 계속거래 일반 규정보다 학원법령이 앞선다. 절차 법령(할부·소비자기본법·방문판매법)은 함께 찾는다.
        return tuple(_academy_hits(registry) + _law_hits(registry))
    try:
        annex = registry.get("gym_annex3_2", version)
    except KeyError:
        return ()
    if not annex.original_text_file or not annex.source_url:
        return ()
    text = (SOURCES_DIR / annex.original_text_file).read_text(encoding="utf-8")
    table, notes = text.split("비고", maxsplit=1)
    before, separator, after = table.partition("\n2. 법 제22조")
    first_note, second_note = re.split(r"\n\s*2\.\s*", notes, maxsplit=1)
    sections = (
        ("비고 1 이용개시일", " ".join(first_note.split()).replace("시 작되는", "시작되는")
         .replace("시작하 는", "시작하는"), "original"),
        ("비고 2 이용료", "2. " + " ".join(second_note.split()).replace("보 증금", "보증금")
         .replace("이용료에포함", "이용료에 포함"), "original"),
        ("별표 가목 환급 기준", before[before.index("1. 법 제22조"):].strip(), "original"),
        ("별표 나목 환급 기준", (separator + after).strip(), "original"),
        ("적용 요건 기록", "\n".join(annex.conditions), "registry"),
    )
    items = [_hit(section, annex.rule_id, annex.version, annex.source_url, excerpt, kind)
             for section, excerpt, kind in sections]
    notice = registry.get("continued_transaction_notice", "2019-9")
    if notice.source_url:
        items.append(_hit("계속거래 고시 참고", notice.rule_id, notice.version, notice.source_url,
                          "\n".join(notice.conditions), "reference"))
    items += _extra_hits(registry, version)
    if version == registry.latest("gym_annex3_2").version:
        items += _law_hits(registry)
    return tuple(items)


# 원문 파일의 '## 머리말' 구역 → 검색 조각 이름. 머리말이 이 접두와 일치하는 구역만 쓴다(없는 구역은 조용히 빠지지 않고 오류).
EXTRA_SECTIONS = (
    ("sports_facility_act", "2026-07-29", True, (
        ("제2조(정의)", "법 제2조 제4·5호 회원·일반이용자 정의"),
        ("제22조(체육시설업자의 준수 사항)", "법 제22조 제1항 이용료 반환"),
        ("제29조(휴업 또는 폐업 통보 등)", "법 제29조 제3·4항 휴업·폐업 통지"),
        ("부칙 <법률 제13976호", "법 부칙 제3조 적용례(2016.2.3.)"),
    )),
    ("sports_facility_decree", "2026-03-26", True, (
        ("제21조의3(이용료나 교습비의 반환)", "시행령 제21조의3 반환 기한·지연이자"),
    )),
    ("continued_transaction_notice", "2019-9", False, (
        ("제1조(목적)", "고시 제1조 목적"),
        ("제2조(정의)", "고시 제2조 정의"),
        ("제3조(적용 범위)", "고시 제3조 적용 범위"),
        ("제4조(위약금 청구 기준)", "고시 제4조 위약금 청구 기준"),
        ("제5조(대금의 환급에 관한 기준)", "고시 제5조 환급 기준"),
        ("제6조(부가상품등의 반환)", "고시 제6조 부가상품등의 반환"),
        ("부칙 <제2019-9호", "고시 부칙 경과조치"),
    )),
)


def read_blocks(text: str) -> dict[str, str]:
    """'## 머리말' 줄로 나뉜 원문 파일을 {머리말: 본문}으로 읽는다. 본문의 줄바꿈과 공백은 그대로 둔다(원문 변형 금지)."""
    blocks: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {head: "\n".join(lines).strip() for head, lines in blocks.items()}


def _extra_hits(registry, version: str) -> list[SourceHit]:
    """법·시행령·고시 원문 조각. 법·시행령 조각은 현행 별표 판본 사건에만 낸다(구판본 사건에 현행 조문을 근거로 내지 않는다)."""
    current_only_ok = version == registry.latest("gym_annex3_2").version
    hits: list[SourceHit] = []
    for rule_id, rule_version, current_only, mapping in EXTRA_SECTIONS:
        if current_only and not current_only_ok:
            continue
        source = registry.get(rule_id, rule_version)
        if not source.original_text_file or not source.source_url:
            continue
        blocks = read_blocks((SOURCES_DIR / source.original_text_file).read_text(encoding="utf-8"))
        for prefix, section in mapping:
            heads = [h for h in blocks if h.startswith(prefix)]
            if len(heads) != 1:
                raise ValueError(f"{source.original_text_file}: '{prefix}' 구역이 정확히 1개여야 합니다(현재 {len(heads)}개).")
            hits.append(_hit(section, rule_id, rule_version, source.source_url, blocks[heads[0]], "original"))
    return hits


# ---------------------------------------------------------------- 순위 검색
BM25_K1, BM25_B, RRF_K, TOP = 1.2, 0.75, 60, 5
# 모델 없이 '관련 가능성'으로 보여 주는 최소 조건. 개발용 질문으로만 정했다.
MIN_BM25, SHOWN_WITHOUT_MODEL = 8.0, 3


def tokens(text: str) -> list[str]:
    """한글은 2글자 단위(한 글자 어절은 그대로), 영숫자는 낱말 단위."""
    out = []
    for run in re.findall(r"[가-힣]+|[a-z0-9]+", text.casefold()):
        if "가" <= run[0] <= "힣" and len(run) > 1:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            out.append(run)
    return out


def bm25_scores(question: str, hits: tuple[SourceHit, ...]) -> list[float]:
    docs = [Counter(tokens(f"{hit.section} {hit.excerpt}")) for hit in hits]
    if not docs:
        return []
    lengths = [sum(doc.values()) for doc in docs]
    average = sum(lengths) / len(lengths)
    scores = [0.0] * len(docs)
    for term in sorted(set(tokens(question))):
        found = sum(term in doc for doc in docs)
        if not found:
            continue
        idf = math.log(1 + (len(docs) - found + 0.5) / (found + 0.5))
        for i, doc in enumerate(docs):
            frequency = doc[term]
            if frequency:
                norm = BM25_K1 * (1 - BM25_B + BM25_B * lengths[i] / average)
                scores[i] += idf * frequency * (BM25_K1 + 1) / (frequency + norm)
    # 등록 메모(적용 요건, 고시 요약)는 원문이 아니므로 낱말 목록에 걸릴 때만 후보가 된다.
    return [score if hit.kind == "original" else 0.0 for hit, score in zip(hits, scores)]


def keyword_scores(question: str, hits: tuple[SourceHit, ...], *, expand: bool = True) -> list[int]:
    query = terms(question)
    scores = []
    for hit in hits:
        score = sum(len(term) ** 2 for term in TOPICS.get(hit.section, ()) if term in query)
        if not score and expand and any(alias in query for alias in QUERY_ALIASES.get(hit.section, ())):
            score = 1   # 정확한 문구가 들어간 근거를 우선하되, 구어체만 있어도 근거를 찾아준다.
        scores.append(score)
    return scores


def _ranking(scores: list) -> list[int]:
    return sorted((i for i, score in enumerate(scores) if score > 0), key=lambda i: (-scores[i], i))


def fuse(*rankings: list[int]) -> list[int]:
    total: dict[int, float] = {}
    for ranking in rankings:
        for rank, index in enumerate(ranking, 1):
            total[index] = total.get(index, 0.0) + 1 / (RRF_K + rank)
    return sorted(total, key=lambda i: (-total[i], i))


# ---------------------------------------------------------------- 쟁점 순위
# 상담 질문은 '해지, 환급, 위약금'이라고 쓰고 조문은 '반환사유, 수강 포기'라고 쓴다. 질문의 쟁점을 먼저 가려
# 업종 기준(별표)을 일반 규정(방문판매법)보다 앞에 둔다. 공개 상담 제목의 개발용 절반만 보고 정했다.
_GA, _NA, _N1 = "gym_annex3_2:ga", "gym_annex3_2:na", "gym_annex3_2:note1"
_A2, _A3, _A3L = "hagwon_decree_annex4:item2", "hagwon_decree_annex4:item3-ga", "hagwon_decree_annex4:item3-na"
_ACT31, _ACT32 = "door_to_door_sales_act:art31", "door_to_door_sales_act:art32"
# (질문 꼴, 헬스장·PT 근거 순서, 학원 근거 순서). 학원 칸이 None 이면 같은 근거를 쓴다. 위에서부터 처음 맞는 쟁점 하나만 쓴다.
ISSUES = (
    # 할부 청약 철회(7일 안의 취소). 폐업·남은 할부금·지급 거절을 묻는 말이 있으면 아래 항변권 쟁점으로 간다.
    (r"^(?!.*(?:폐업|폐점|남은할부|지급거절|지급을거절|항변))(?=.*할부)"
     r"(?=.*(?:철회|(?:(?<!\d)7일|일주일|칠일).*(?:취소|해지|환불|무를|무르|물러)|(?:취소|해지|환불).*(?:(?<!\d)7일|일주일|칠일)))",
     ("installment_transactions_act:art8", "installment_transactions_decree:art6", "installment_transactions_act:art9"), None),
    (r"(?:할부|카드|거절).*얼마이상|얼마이상.*(?:할부|카드|거절)",
     ("installment_transactions_decree:art11", "installment_transactions_act:art16"), None),
    (r"항변|할부|카드.{0,4}(?:대금|값).{0,6}(?:정지|거절|안)",
     ("installment_transactions_act:art16", "installment_transactions_decree:art11"), None),
    (r"(?:피해구제|소비자원).*(?:며칠|언제|얼마나걸)", ("consumer_framework_act:art58", "consumer_framework_act:art55"), None),
    (r"사은품|경품", ("continued_transaction_notice:art6",), None),
    (r"독서실", (), ("hagwon_decree_annex4:item3-ga-studyroom", _A3L)),
    (r"인터넷강의|온라인강의|원격|녹화강의|인강", (), ("hagwon_decree_annex4:note2",)),
    (r"(?:규정|조항|약정|얘기|내용).{0,5}없", ("sports_facility_act:art22", "sports_facility_decree:art21-3"), (_A3, _A3L)),
    (r"(?:며칠|언제까지|기한|늦게|지연).{0,12}(?:환불|환급|반환|이자|돌려|줘|주)|(?:환불|환급|반환|돌려).{0,8}(?:며칠|언제까지|기한|늦|지연)",
     ("sports_facility_decree:art21-3",), ("hagwon_decree:art18", _A3, _A3L)),
    (r"폐업|폐강|폐쇄|폐점|부도|망했|망해|영업(?:을)?중단|강습중지|수업을못하게|(?:클럽|헬스장|업체|사업자|학원)(?:의|측)?사정|일방적",
     (_NA, "sports_facility_act:art29"), (_A2,)),
    (r"위약금|수수료.{0,4}공제|비용.{0,3}(?:청구|공제)|정상가",
     (_GA, "continued_transaction_notice:art4", _ACT32), (_A3, _A3L)),
    (r"(?:이용|개시|시작|수강)(?:하기)?전|이용하지못|한번도", (_GA, _N1), (_A3, _A3L)),
    (r"해지|해약|취소|철회|환급|환불|반환|수강료|단축|그만|양도만|못다[니녀닐]|이사(?:가|를|때문|해서)", (_GA, _ACT31), (_A3, _A3L)),
)
# 이 말이 있으면 환급 쟁점이 아니다(다침, 분실, 유학 대행, 운전면허 학원 등 등록한 법령 밖).
OUTSIDE = re.compile(r"부상|상해|사고|분실|도난|현금영수증|세금|착오|잘못결제|전형료|유학원|어학연수|"
                     r"운전(?:면허)?학원|사물함사용료지급")
ISSUE_WEIGHT = 3
# 다침 질문. 치료비나 배상을 묻거나 환급 얘기가 없으면 등록한 법령에 근거가 없으므로 1372 로 안내한다.
# "다쳐서 못 다니는데 환불되나요"는 본인 사정으로 해지하는 환급 질문이므로 환급 기준을 찾는다.
# 다침 낱말은 띄어쓰기를 지우기 전의 원문에서 찾는다("한다 치면"이 '다치'가 되지 않게).
INJURY = re.compile(r"다[치쳐쳤친]|찔[려렸린리]|치료비|병원")
_COMPENSATION = re.compile(r"치료비|병원비|배상|보상|합의금|보험")
_REFUND_TALK = re.compile(r"해지|해약|환급|환불|반환|돌려|위약금|그만|못다[니녀닐]|취소")


def is_injury(question: str) -> bool:
    query = terms(question)
    return bool(INJURY.search(question)) and (bool(_COMPENSATION.search(query)) or not _REFUND_TALK.search(query))


def mentions_injury(question: str) -> bool:
    return bool(INJURY.search(question))


def issue_ranking(question: str, hits: tuple[SourceHit, ...]) -> list[int]:
    query = terms(question)
    if OUTSIDE.search(query) or is_injury(question):
        return []
    place = {hit.source_id: i for i, hit in enumerate(hits)}
    academy = any(hit.industry == "academy" for hit in hits)
    for pattern, gym, other in ISSUES:
        if re.search(pattern, query):
            return [place[source_id] for source_id in (other if academy and other is not None else gym)
                    if source_id in place]
    return []


def retrieve(question: str, version: str, *, expand: bool = True, industry: str = "gym",
             top: int = TOP) -> list[SourceHit]:
    """업종·판본으로 거른 뒤 BM25 순위와 낱말 순위를 결합해 상위 top 개를 돌려준다. 같은 입력이면 같은 순서다."""
    if is_injury(question):
        return []
    hits = corpus(version, industry)
    order = fuse(*[issue_ranking(question, hits)] * ISSUE_WEIGHT,
                 _ranking(keyword_scores(question, hits, expand=expand)), _ranking(bm25_scores(question, hits)))
    return [hits[i] for i in order[:top]]


def related(question: str, version: str, *, industry: str = "gym") -> list[SourceHit]:
    """모델 판정 없이 보여 줄 '관련 가능성이 있는 근거'. 낱말 목록에 걸리거나 BM25 점수가 최소치 이상인 후보만."""
    if is_injury(question):
        return []
    hits = corpus(version, industry)
    keywords, scores = keyword_scores(question, hits), bm25_scores(question, hits)
    issues = issue_ranking(question, hits)
    order = fuse(*[issues] * ISSUE_WEIGHT, _ranking(keywords), _ranking(scores))
    return [hits[i] for i in order if i in issues or keywords[i] or scores[i] >= MIN_BM25][:SHOWN_WITHOUT_MODEL]


def retrieve_sections(question: str, version: str, sections: tuple[str, ...] = (),
                      *, industry: str = "gym") -> list[SourceHit]:
    """등록된 판본의 섹션만 조회한다. 섹션을 주지 않으면 관련 가능성이 있는 후보를 돌려준다."""
    if not sections:
        return related(question, version, industry=industry)
    by_section = {hit.section: hit for hit in corpus(version, industry)}
    return [by_section[section] for section in sections if section in by_section]
