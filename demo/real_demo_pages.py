"""실제 모델 시연용 신규 가상 증빙(처음 보는 서식). 모든 인물·번호·사업자는 가상이다.

기존 시연 세트(set7)와 사업자·이름·날짜·항목 표기를 다르게 해서 '처음 보는 영수증을 실제 모델이 읽는' 장면에 쓴다.
산식 숫자는 대표 시연과 같다: 정상가 360,000원 · 결제 300,000원 · 90일 · 이용 37일 → 사업자 안내 122,000원
(148,000원 + 위약금 30,000원 공제), 환불지기 표시액 146,667원, 차이 24,667원.
날짜: 이용 시작 2026-03-02, 해지 요청 2026-04-07 14:30(이용 37일째), 사업자 접수 2026-04-08 09:30.

정답(truth)은 이 파일이 직접 적는다. 제품 규칙 모듈(refundkeeper.rules)을 import 하지 않는다.
"""
DISCLAIMER = "※ 공모전 시연용 가상 문서입니다. 실존 인물·사업자와 무관합니다."
BIZ = "가상스카이핏 주식회사"
MEMBER = "정가상"
SENSITIVE = [MEMBER, "010-0000-4321", "010-0000-8765", "000202-3000000", "0000-0000-0000-4321"]

CONTRACT_P1 = ["가상스카이핏 클럽 회원 약정서", DISCLAIMER, "",
               f"운영사: {BIZ}", f"회원 성함: {MEMBER}", "휴대전화: 010-0000-4321", "주민등록번호: 000202-3000000",
               "약정일: 2026년 2월 27일",
               "서비스 이용 기간: 2026년 3월 2일 ~ 2026년 5월 30일",
               "이용 일수 합계: 90일",
               "정상가(회원 게시가): 360,000원", "약정 할인가: 300,000원"]
CONTRACT_P2 = ["제2조(이용료 납부)", "이용료는 약정일에 일시불로 납부한다.", "",
               "제3조(시설 이용)", "운영시간은 평일 06:00부터 23:00까지이며 일요일은 18:00에 종료한다.",
               "회원증은 본인만 사용할 수 있고 분실하면 즉시 알려야 한다.", "",
               "서명: ________ (가상)"]
RECEIPT = ["가상스카이핏 결제 영수증", DISCLAIMER, "", "승인일시: 2026년 2월 27일 15:42", "결제수단: 체크카드",
           "카드번호: 0000-0000-0000-4321", "승인금액: 300,000원", "승인번호: 00000001"]
NOTICE = ["회원권 해지 신청 기록", DISCLAIMER, "", f"신청인: {MEMBER}", "수신 번호: 010-0000-8765",
          "해지 요청일시: 2026년 4월 7일 14:30", "전송방법: 문자메시지 전송 (화면 캡처 첨부)"]
VISIT_LOG = ["가상스카이핏 방문 기록", DISCLAIMER, "", f"회원명: {MEMBER}",
             "첫 방문일: 2026년 3월 2일", "마지막 방문일: 2026년 3월 30일"]
SELLER_REPLY = ["가상스카이핏 회원 안내문", DISCLAIMER, "", f"회원명: {MEMBER}",
                "귀하의 해지 신청은 2026년 4월 8일 09:30 접수되었습니다.",
                "환급 예정 금액: 122,000원", "[공제 내역]",
                "정상가 기준 이용료(37일): 148,000원", "위약금(10%): 30,000원"]


def doc_lines() -> dict[str, tuple[str, list[list[str]]]]:
    pages = []
    for number, body in enumerate((CONTRACT_P1, CONTRACT_P2), start=1):
        pages.append(list(body) + ["", f"- {number} / 2 쪽 -"])
    return {"contract": ("contract", pages), "receipt": ("receipt", [list(RECEIPT)]),
            "notice": ("termination_notice", [list(NOTICE)]), "visit_log": ("other", [list(VISIT_LOG)]),
            "seller_reply": ("seller_reply", [list(SELLER_REPLY)])}


def _field(value, doc, page, quote):
    return {"value": value, "doc_id": doc, "page": page, "quote": quote}


def truth(name: str, paths: dict[str, list[str]]) -> dict:
    fields = {
        "termination_requested_at": _field("2026-04-07 14:30", "notice", 1, "2026년 4월 7일 14:30"),
        "termination_proof": _field("문자메시지 전송", "notice", 1, "문자메시지 전송"),
        "first_visit": _field("2026-03-02", "visit_log", 1, "2026년 3월 2일"),
        "list_price": _field("360000", "contract", 1, "360,000원"),
        "discounted_price": _field("300000", "contract", 1, "300,000원"),
        "contract_start": _field("2026-03-02", "contract", 1, "2026년 3월 2일"),
        "contract_days": _field("90", "contract", 1, "90일"),
        "paid_amount": _field("300000", "receipt", 1, "300,000원"),
        "termination_arrived_at": _field("2026-04-08 09:30", "seller_reply", 1, "2026년 4월 8일 09:30"),
        "vendor_refund_amount": _field("122000", "seller_reply", 1, "122,000원"),
    }
    extra = [{"field": "vendor_deduction_item", "value": "정상가 기준 이용료(37일)|148000", "doc_id": "seller_reply",
              "page": 1, "quote": "정상가 기준 이용료(37일): 148,000원"},
             {"field": "vendor_deduction_item", "value": "위약금(10%)|30000", "doc_id": "seller_reply",
              "page": 1, "quote": "위약금(10%): 30,000원"}]
    docs = [{"doc_id": d, "kind": k, "pages": paths[d]} for d, (k, _) in doc_lines().items()]
    return {"set": name, "docs": docs, "fields": fields, "extra_items": extra, "sensitive": SENSITIVE,
            "expect": {"refund_clause": False, "declared_total_pages": 2, "receipt_present": True,
                       "amount_conflict": False},
            # 시연 흐름의 기대 화면 값(대표 시연과 같은 숫자). 환불지기가 낸 값과 대조할 때 쓴다.
            "demo_expect": {"stage1": {"result_status": "hold", "blocking_field": "paid_amount"},
                            "final": {"vendor_refund_amount": "122000", "displayed_amount": "146667",
                                      "gap": "24667", "seller_formula_status": "hypothesis",
                                      "versions": [1, 2]}}}
