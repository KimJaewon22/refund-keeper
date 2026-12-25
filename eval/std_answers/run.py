"""한국소비자원 표준답변으로 검색을 평가한다. 기준은 CRITERIA.md. 사용: uv run python -m eval.std_answers.run <csv> <결과.json>"""
import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path

from eval.retrieval_eval import evaluate, matches, version_for
from refundkeeper.assistant import retrieval as r

GYM = re.compile(r"헬스|피트니스|휘트니스|체력\s*단련|(?<![A-Za-z])PT(?![A-Za-z])|퍼스널\s*트레이닝", re.I)
ACADEMY = re.compile(r"학원|교습|수강료")
INSTALLMENT = re.compile(r"할부.{0,30}(?:항변|철회)|항변권")
VENDOR = re.compile(r"폐업|폐강|폐쇄|폐점|부도|영업.{0,3}(?:중단|정지)|휴업|(?:사업자|업체|학원|헬스장).{0,5}(?:사정|귀책|책임)|일방적")
OWN = re.compile(r"해지|해약|취소|환급|환불|반환|중도|그만|위약금")
STANDARD = re.compile(r"소비자\s*분쟁\s*해결\s*기준|환급\s*기준|반환\s*기준")
DOT = r"\s*[·ㆍ.∙・‧]?\s*"
LAWS = (("door_to_door_sales_act", r"방문\s*판매\s*(?:등에\s*관한\s*법률|법)"),
        ("installment_transactions", r"할부\s*거래(?:에\s*관한\s*법률|법)"),
        ("consumer_framework_act", r"소비자\s*기본법"),
        ("sports_facility", rf"체육\s*시설의\s*설치{DOT}이용에\s*관한\s*법률|체육\s*시설법"),
        ("hagwon", rf"학원의\s*설립{DOT}운영\s*및\s*과외\s*교습에\s*관한\s*법률|학원법"),
        ("other", r"민법|상법|약관(?:의\s*규제|규제법)|전자상거래|표시{DOT}광고|할인\s*판매".replace("{DOT}", DOT)))
TOKEN = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in LAWS)
                   + r"|(?P<decree>시행령)|(?P<article>제\s*(?P<no>\d+)\s*조(?:\s*의\s*(?P<sub>\d+))?)|(?P<annex>별표\s*4(?!\d))")


def citations(answer: str) -> list[dict]:
    gold, law, decree, at = [], None, False, 0
    for m in TOKEN.finditer(answer):
        kind = m.lastgroup
        if kind in dict(LAWS):
            law, decree, at = kind, False, m.end()
        elif kind == "decree" and law and m.start() - at < 40:
            decree, at = True, m.end()
        elif kind == "annex" and law == "hagwon":
            gold.append({"rule_id": "hagwon_decree_annex4", "section_contains": ""})
        elif kind == "article" and law and law != "other" and m.start() - at < 200:
            number = f"제{m['no']}조" + (f"의{m['sub']}" if m["sub"] else "")
            rule = {"installment_transactions": "installment_transactions_decree" if decree else "installment_transactions_act",
                    "sports_facility": "sports_facility_decree" if decree else "sports_facility_act",
                    "hagwon": "hagwon_decree" if decree else None,
                    "door_to_door_sales_act": None if decree else law,
                    "consumer_framework_act": None if decree else law}[law]
            if rule:
                gold.append({"rule_id": rule, "section_contains": number})
            at = m.end()
    if re.search(r"계속\s*거래.{0,30}고시", answer):
        gold.append({"rule_id": "continued_transaction_notice", "section_contains": ""})
    return [g for i, g in enumerate(gold) if g not in gold[:i]]


def industry_of(item: str, question: str) -> str | None:
    text = f"{item} {question}"
    if GYM.search(text):
        return "gym"
    if ACADEMY.search(text):
        return "academy"
    return "gym" if INSTALLMENT.search(text) else None


def present(gold: dict, industry: str) -> bool:
    return any(matches(hit, [gold]) for hit in r.corpus(version_for(industry), industry))


def gold_of(question: str, answer: str, industry: str) -> list[dict]:
    gold = [g for g in citations(answer) if present(g, industry)]
    if gold or not STANDARD.search(answer):
        return gold
    if VENDOR.search(question):
        rule, part = ("gym_annex3_2", "나목") if industry == "gym" else ("hagwon_decree_annex4", "제2호")
    elif OWN.search(question):
        rule, part = ("gym_annex3_2", "가목") if industry == "gym" else ("hagwon_decree_annex4", "제3호")
    else:
        return []
    return [{"rule_id": rule, "section_contains": part}]


def cases(path: Path) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(path.read_bytes().decode("cp949"))))
    seen, out = set(), []
    for index, row in enumerate(rows, 1):
        case_id = row["번호"].strip() or f"row{index}"
        if case_id in seen:
            case_id = f"{case_id}-row{index}"
        seen.add(case_id)
        industry = industry_of(row["품목명"], row["질문"])
        if industry:
            out.append({"id": case_id, "industry": industry, "question": row["질문"],
                        "gold": gold_of(row["질문"], row["답변"], industry)})
    return out


def order_key(case: dict) -> str:
    return hashlib.sha256(case["id"].encode("utf-8")).hexdigest()


def main() -> None:
    source, target = Path(sys.argv[1]), Path(sys.argv[2])
    if target.exists():
        raise SystemExit(f"{target} 가 이미 있습니다. 처음 결과는 덮어쓰지 않습니다.")
    selected = cases(source)
    report = evaluate(selected)
    keys = ("hit1", "hit3", "mrr", "refused_unanswerable", "refused_answerable")
    out = {"csv_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "selected": len(selected),
           "no_source": sum(not c["gold"] for c in selected),
           "by_industry": {i: sum(c["industry"] == i for c in selected) for i in ("gym", "academy")},
           "summary": {method: {k: m[k] for k in keys} for method, m in report.items()},
           "rows": [{"id": c["id"], "industry": c["industry"], "gold": c["gold"], "rank": row["rank"],
                     "refused": row["refused"], "found": row["found"]}
                    for c, row in zip(selected, report["결합"]["rows"])]}
    target.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: out[k] for k in ("selected", "no_source", "by_industry", "summary")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
