"""등록된 법령 원문 및 판본 메타데이터를 사용하는 로컬 근거 검색."""
import re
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

# 구어체를 검색 후보에 추가한다. 증빙의 원문이나 사실 필드는 이 사전으로 수정하지 않는다.
QUERY_ALIASES = {
    "비고 1 이용개시일": ("운동처음간날", "처음간날", "첫피티", "등록만하고안갔", "운동안갔", "처음출석"),
    "비고 2 이용료": ("락커비", "사물함값", "가입할때낸돈", "등록할때낸돈", "처음낸돈", "실제로낸돈", "맡겨둔돈"),
    "별표 가목 환급 기준": ("사정이생겨", "개인일로", "제가그만", "남은기간계산", "몇번이나썼"),
    "별표 나목 환급 기준": ("영업을접", "장사를접", "아예닫", "폐점", "운영을중단", "문을닫", "가게가없어"),
    "적용 요건 기록": ("계약서에정해", "약관에적혀", "열두달", "일년짜리", "1년짜리", "환불조항"),
    "계속거래 고시 참고": ("공정위고시", "중간에그만두는계속계약", "계속이용계약"),
}


@lru_cache(maxsize=2)
def corpus(version: str) -> tuple[SourceHit, ...]:
    registry = get_registry()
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
    items = [SourceHit(section=section, rule_id=annex.rule_id, version=annex.version,
                       source_url=annex.source_url, excerpt=excerpt, kind=kind)
             for section, excerpt, kind in sections]
    notice = registry.get("continued_transaction_notice", "2019-9")
    if notice.source_url:
        items.append(SourceHit(section="계속거래 고시 참고", rule_id=notice.rule_id, version=notice.version,
                               source_url=notice.source_url, excerpt="\n".join(notice.conditions), kind="reference"))
    items += _extra_hits(registry, version)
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
            hits.append(SourceHit(section=section, rule_id=rule_id, version=rule_version, source_url=source.source_url,
                                  excerpt=blocks[heads[0]], kind="original"))
    return hits


def retrieve_sections(question: str, version: str, sections: tuple[str, ...] = ()) -> list[SourceHit]:
    """등록된 판본의 섹션만 조회한다. 섹션을 주지 않으면 일반 검색을 사용한다."""
    if not sections:
        return retrieve(question, version)
    by_section = {hit.section: hit for hit in corpus(version)}
    return [by_section[section] for section in sections if section in by_section]


def retrieve(question: str, version: str, *, expand: bool = True) -> list[SourceHit]:
    query = terms(question)
    ranked = []
    for hit in corpus(version):
        matched = [term for term in TOPICS.get(hit.section, ()) if term in query]
        score = sum(len(term) ** 2 for term in matched)
        if not score and expand and any(alias in query for alias in QUERY_ALIASES.get(hit.section, ())):
            # 정확한 문구가 들어간 근거를 우선하되, 구어체만 있어도 근거를 찾아준다.
            score = 1
        if score:
            ranked.append((score, hit))
    if not ranked:
        return []
    return [hit for _, hit in sorted(ranked, key=lambda scored: scored[0], reverse=True)[:2]]
