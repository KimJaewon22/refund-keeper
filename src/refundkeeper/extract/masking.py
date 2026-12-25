"""외부 전송 전 민감정보 마스킹 (로컬 OCR 기반) + 마스킹 전/후 비교 로그.

- 패턴: 주민등록번호, 전화번호(하이픈 없음·띄어쓰기·점·국제번호·지역번호), 카드번호, 계좌번호, 이메일, 주소(라벨 뒤), 라벨 뒤 이름.
- OCR 단어 단위로 마스킹하고, 같은 영역을 이미지에서 검게 칠한 마스킹본을 만든다(외부 VLM에는 마스킹본만).
- 비교 로그는 기본적으로 원본 값을 저장하지 않는다(sha256 앞 12자리만). 가상 데이터 시연에서만
  include_raw=True 로 원문 발췌를 남길 수 있다.
- 이름 문맥 규칙(로컬·무료): 채팅 발화자 접두('오전 10:32 김가상:'), 호칭('홍가상 님', '홍관장', '김 트레이너'),
  직함·수신인 뒤 이름('원장 황가상'). 모두 흔한 성씨로 시작하는 3글자(복성 4글자) 후보만 잡고, 일반 단어 접두 목록으로 오탐을 줄인다.
  구어체 채팅 줄의 발화자 접두("별명 : 말…요")와 밑줄 아이디(late_otter_00)는 성씨와 무관하게 잡는다(사업자·안내 역할 단어는 제외).
  말 속에 섞인 2글자 이름, 성씨 목록에 없는 성, 직함·성씨 없는 호칭, 숫자가 붙은 닉네임(계단대장42)은 잡지 못한다.
  로컬 NER 모델은 다운로드·설치 부담 때문에 쓰지 않았다.
- 사용자가 직접 지정하는 수동 마스킹 영역(ManualMaskRegion)을 지원한다. 영역이 바뀌면 마스킹 이벤트가 달라져 지문이 바뀌고 이전 승인은 무효가 된다.
- 한계: 정규식 기반이라 모든 개인정보를 잡는다고 보장하지 않는다. 한글로 쓴 숫자(공일공)는 못 잡는다.
  재현율은 eval/cases/synthetic/masking_samples.json 으로 측정한다(tests/test_masking_recall.py). 사용자 검토 단계(mask → 사용자 검토)가 필요하다.
"""
import hashlib
import json
import re
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field, model_validator

from refundkeeper.extract.ocr import OcrPage

MASK_TOKEN = "[마스킹]"

_SEP = r"[-.\s/_]{0,3}"
_SURNAMES = ("김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노하곽성차주우구민나진지엄채원천방공"
             "변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예경봉사부황")
_NAME = rf"(?:(?:남궁|황보|제갈|선우|독고|사공)[가-힣]{{1,2}}|[{_SURNAMES}][가-힣]{{2}})"
# 일반 단어가 성씨 글자로 시작해 이름으로 오인되는 경우(접두 일치). 새 문맥 규칙의 후보에만 적용한다.
_NOT_NAME_PREFIX = ("고객", "회원", "이용", "정보", "정기", "정산", "정상", "정지", "최종", "최대", "최소", "최근", "최초", "신청",
                    "한도", "한번", "조항", "조건", "임시", "임대", "강사", "배송", "배달", "서비스", "서류", "문의", "문자",
                    "대표", "담당", "관리", "안내", "오늘", "오전", "오후", "전체", "전화", "전액", "주문", "주소", "주말", "성명",
                    "공지", "공휴", "양도", "원본", "원금", "연장", "연락", "우편", "유효", "유료", "남은", "노쇼", "송금", "진행",
                    "차감", "추가", "선택", "선불", "소정", "소비", "사용", "사업", "사은", "방문", "부가", "부분", "변경", "백업",
                    "지급", "지점", "지정", "기간", "기본", "기타", "마감", "명시", "예약", "예금", "인정", "인하", "제공", "제외",
                    "제한", "제품", "천재", "하루", "허용", "구매", "구독", "국내", "금액", "나머지", "도중", "민원", "여부", "위약",
                    "요금", "가입", "해지", "환불", "결제", "고정", "반환", "공급", "권리", "수수", "용도", "양식", "한달",
                    "선생", "사장", "사모", "어머", "아버", "어르", "아드", "남편", "방문", "문의", "주인", "여러분", "최저", "명의", "이름", "성함")
_NOT_NAME_EXACT = ("정관장",)  # 브랜드명(정+관장 으로 오인)
_TITLES = r"(?:관장|트레이너|코치|실장|팀장|원장|대표|선생|쌤)"
_TS = r"\[?(?:오전|오후)\s*\d{1,2}:\d{2}\]?"
# 이름 문맥 규칙: kind 는 'name'. 1번 그룹이 이름이다.
NAME_CONTEXT_PATTERNS: list[re.Pattern] = [
    re.compile(rf"(?m)^[ \t]*{_TS}[ \t]*({_NAME})(?![가-힣])[ \t]*[:：]"),                      # 채팅 발화자 접두
    re.compile(rf"(?<![가-힣])({_NAME})[ \t]*(?:회원님|고객님|님|씨)"),            # 호칭(홍가상 님)
    re.compile(rf"(?<![가-힣])([{_SURNAMES}])[ \t]*{_TITLES}"),                                  # 홍관장, 김 트레이너
    re.compile(rf"(?<![가-힣])({_NAME})[ \t]*{_TITLES}"),                                        # 홍가상 관장
    re.compile(rf"(?:(?m:^)|(?<=[ \t]))({_NAME})(?![가-힣])[ \t]*[:：][ \t]*(?=[^ \t\n:：])"),  # 시각 없는 발화자 접두(이름 : 말)
    re.compile(rf"\[({_NAME})\]"),                                                              # 대괄호 발화자 표기
    re.compile(rf"(?<![가-힣])({_NAME})(?:한테|에게|께서)"),                                     # 사람에게만 붙는 조사
    re.compile(rf"(?<![가-힣])([{_SURNAMES}][OoOx○●◯*×ㅇ]{{2}})(?=님|씨|(?![가-힣A-Za-z]))"),    # 일부만 가린 이름(김OO, 배○○, 배○○님)
    re.compile(rf"(?:관장|트레이너|코치|실장|팀장|원장|대표|담당자?|수취인|고객|회원|발신인|수신인|예약자|보낸\s*사람|받는\s*사람)[ \t]+({_NAME})(?![가-힣])"),
    # 이름을 묻고 답하는 문장: "명의는 서하윤으로", "이름은 구예담이에요". 단서 낱말 바로 뒤의 이름만 가린다.
    re.compile(rf"(?:이름|성함|명의|예약자|신청자|가입자|결제자|수령인|예금주|보호자)[ \t]*(?:은|는|이|가|라|로|[:：])?[ \t]*(?!명의|이름|성함)({_NAME})"
               rf"(?=(?:으로|이라고|이에요|예요|입니다|이요|이고|이며|님|씨)|(?![가-힣]))"),
    # 자기소개 문장: "저는 탁서진이라고 합니다", "저 방금 결제한 차민서입니다", "저 이도윤 회원인데요".
    re.compile(rf"(?<![가-힣])(?:저는|제가|저)[ \t]*(?:(?:방금|지금|아까|오늘)[ \t]*)?(?:[가-힣]{{1,6}}[ \t]+)?({_NAME})"
               rf"(?=이라고|입니다|인데요|이에요|예요|이요|[ \t]*(?:회원|고객|수강생)(?:님|인데요|이에요|입니다))"),
]
# 구어체 발화자 접두: "별명 : 말(문장 끝이 구어체)" 형태의 채팅 줄. 이름·닉네임·2글자 이름 모두 해당하며 성씨 목록에 의존하지 않는다.
# 문서의 "라벨 : 값" 줄과 헷갈리지 않게 (1) 말이 두 어절 이상이고 (2) 구어체 어미(요·죠·용·네·ㅋ·ㅠ·?·! 등)로 끝나며
# (3) 사업자·안내 역할 단어가 아닌 경우만 가린다. 역할 단어를 가리면 누가 사업자인지 알 수 없게 되므로 제외한다.
_SPEAKER_ROLES = frozenset((
    "안내", "상담", "문의", "답변", "직원", "센터", "고객", "회원", "관리자", "담당자", "운영", "시스템", "알림", "공지", "접수",
    "사장", "대표", "점장", "매니저", "사업자", "판매자", "구매자", "소비자", "데스크", "카운터", "헬스장", "상담사", "상담원",
    "챗봇", "고객센터", "고객지원", "이용자", "질문", "문의사항", "참고", "주의", "비고", "결과", "내용", "요약", "설명", "메모",
    "기타", "사유", "사항", "나", "저", "손님", "원장", "관장", "코치", "트레이너", "사무실", "본사", "지점", "프론트"))
SPEAKER_CONVERSATIONAL = re.compile(
    rf"(?m)^[ \t]*(?:{_TS}[ \t]*)?([가-힣A-Za-z0-9_]{{2,12}})[ \t]*[:：][ \t]*(?=\S+[ \t]+\S[^\n]*?(?:요|죠|용|욤|염|네|어|ㅋ+|ㅎ+|ㅠ+|ㅜ+|[?!~])[ \t]*$)")
# 밑줄로 이어 쓴 아이디형 닉네임(late_otter_00, 구름젤리_밤). 글자가 하나도 없는 날짜·번호(2026_11_20)는 제외한다.
_HANDLE = re.compile(r"(?<![\w@.])((?=[\w]*[가-힣A-Za-z])[가-힣A-Za-z0-9]{2,}(?:_[가-힣A-Za-z0-9]+)+)(?![\w])")
_BANKS = ("국민|농협|신한|우리|하나|기업|카카오뱅크|카뱅|케이뱅크|토스뱅크|우체국|새마을|수협|SC제일|제일|씨티|부산|대구|광주|전북|경남|제주|IBK|KB")
# 순서가 우선순위다(앞선 패턴과 겹치는 span 은 건너뜀). 그룹이 있으면 1번 그룹만 가린다(라벨은 남김).
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("rrn", re.compile(r"(?<!\d)\d{6}\s*-?\s*[1-4]\d{6}(?!\d)")),
    ("card", re.compile(r"(?<!\d)\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}(?!\d)")),
    ("phone", re.compile(rf"(?<!\d)01[016789]{_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)")),
    ("phone", re.compile(rf"(?<!\d)\(01[016789]\){_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)")),   # (010)0000-1234
    ("phone", re.compile(r"(?<!\d)\(0(?:2|[3-6]\d)\)\s*\d{3,4}[-.\s]\d{4}(?!\d)")),        # (02) 000-0000
    ("phone", re.compile(rf"\+82{_SEP}1[016789]{_SEP}\d{{3,4}}{_SEP}\d{{4}}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)0(?:2|[3-6]\d)[-.\s]\d{3,4}[-.\s]\d{4}(?!\d)")),  # 지역번호(구분자 필수)
    # 라벨 뒤 계좌번호: 은행명이 끼어도 된다
    ("account", re.compile(r"계좌(?:번호)?\s*[:：]?\s*(?:[가-힣]{2,6}\s+)?(\d[\d\s-]{7,20}\d)")),
    ("account", re.compile(r"(?<!\d)\d{2,6}-\d{2,6}-\d{2,8}(?:-\d{1,4})?(?!\d)")),
    # 은행명 뒤 하이픈 없는/띄어 쓴 계좌번호(라벨 없음): 숫자 10~16자리
    ("account", re.compile(rf"(?:{_BANKS})(?:은행)?\s*[:：]?\s*(\d(?:[\s-]?\d){{9,15}})(?!\d)")),
    ("card", re.compile(r"(?<!\d)\d{4}[-\s]\*{4}[-\s]\*{4}[-\s]\d{4}(?!\d)")),               # 0000 **** **** 0073
    ("card", re.compile(r"\*{4}[-\s]?(\d{4})(?!\d)")),                                          # ****-0062
    ("account", re.compile(r"(?<!\d)\d{2,6}-\*{1,6}-(\d{2,8})(?!\d)")),                         # 000-**-0056
    # 끝자리만 말하는 경우: 같은 줄에 카드/계좌/통장이 있고 끝·뒤·끝번호 뒤에 4~6자리 숫자
    ("account", re.compile(r"(?:계좌|통장|카드)[^\n]{0,20}?(?:끝\s*번호|끝|뒤|뒷)[^\n\d]{0,8}?(?<!\d)(\d{4,6})(?!\d)")),
    ("account", re.compile(r"(?:끝\s*번호|끝|뒤)[^\n\d]{0,8}?(?<!\d)(\d{4,6})(?!\d)[^\n]{0,10}?(?:계좌|통장|카드)")),
    ("email", re.compile(r"[\w.+-]+\s?@\s?[\w-]+\.[\w.-]+")),
    # 라벨(성명:, 회원명 등) 뒤의 이름. 띄어 쓴 이름(홍 가 상)도 처리한다.
    ("name", re.compile(r"(?:성\s?명|회\s?원\s?명|이\s?름|예\s?금\s?주|신\s?청\s?인)\s*[:：]?\s*((?:[가-힣]\s){1,3}[가-힣](?![가-힣])|[가-힣]{2,4}(?![가-힣]))")),
    ("address", re.compile(r"주소\s*[:：]?\s*(.+)")),
    ("address", re.compile(r"(?<![가-힣])([가-힣]{2,8}(?:로|길)\s?\d{1,4}(?:-\d{1,4})?)(?![\d가-힣]*(?:번|회|개|일|분|시|원|명|차|개월))")),
    ("address", re.compile(r"(?<![가-힣])([가-힣]{2,8}로[ \t]?\d{1,4}번길(?:[ \t]?\d{1,4}(?:-\d{1,4})?)?)")),   # 판교로 256번길 12
    ("address", re.compile(r"(?<![가-힣])([가-힣]{2,8}(?:골목|마을))(?=[이은는을를에도의과와로]|(?![가-힣]))")),   # 동네 이름(바람골목, 해오름마을, 연꽃마을이에요)
    ("nickname", _HANDLE),
    # 닉네임을 묻고 답하는 문장: "닉네임은 보라돌이99예요", "채팅방 이름이 꽃게탕러버로 ...".
    # 단서 낱말 바로 뒤의 3글자 이상만 가린다. 서술어 어미로 끝나는 말(필수예요, 바뀌었어요, 뭐예요)은 닉네임이 아니므로 제외하고,
    # 맨 '요' 조사는 "알려드리면"처럼 답을 말하는 동사가 있을 때만 허용한다. 조사는 남긴다.
    ("nickname", re.compile(r"(?:닉네임|별명|대화명|프로필[ \t]*(?:이름|명)|톡[ \t]*이름|(?:단톡|채팅|오픈채팅)방?[ \t]*이름)"
                            r"[ \t]*(?:은|는|이|가|이란|[:：])?[ \t]*"
                            r"([가-힣A-Za-z0-9]{3,12}?)"
                            r"(?<!어요)(?<!아요)(?<!에요)(?<!예요)(?<!해요)(?<!니다)(?<!죠)(?<!까요)(?<!세요)(?<!네요)(?<!군요)(?<!나요)"
                            r"(?=(?:이에요|예요|이요|이야|이라고|라고|입니다|으로|로)?(?:[ \t.,!?~]|$))")),
    ("nickname", re.compile(r"(?:닉네임|별명|대화명|프로필[ \t]*(?:이름|명)|톡[ \t]*이름)[ \t]*(?:은|는)?[ \t]*"
                            r"(?:말씀드리면|알려드리면|말하면|적으면)[ \t]*"
                            r"([가-힣A-Za-z0-9]{3,12}?)(?=(?:이에요|예요|이요|이야|이라고|라고|입니다|으로|로|요)?(?:[ \t.,!?~]|$))")),
    # "단톡방에서 저는 햇살가득으로 활동해요"
    ("nickname", re.compile(r"(?:단톡|톡|채팅|오픈채팅)방?[ 	]*(?:에서|에)[ 	]*(?:저는|제가)?[ 	]*"
                            r"([가-힣A-Za-z0-9]{3,12}?)(?=(?:으로|로)[ 	]*(?:활동|들어|입장|참여|가입))")),
    ("address", re.compile(r"([가-힣]{2,10}(?:빌라|아파트|맨션|타워|빌딩|오피스텔|하우스)?\s*\d{1,4}\s*동\s*\d{1,4}\s*호)")),
    # "다니던 곳은 노을 스튜디오였어요", "예전에 다니던 데는 은하수 아카데미였어요": 다니던·등록한 곳을 가리키는 문맥의 상호명.
    ("branch", re.compile(r"(?:다니던|다니는|등록한|등록했던|갔던|이용하던|이용하는)[ 	]*(?:곳|데)?[ 	]*(?:은|는|이|가)?[ 	]*"
                          r"([가-힣]{2,8}[ 	]?(?:아카데미|스튜디오|센터|클럽|짐|라운지|피트니스|학원|체육관|도장))"
                          r"(?=(?:이에요|예요|이었어요|였어요|입니다|이요|요|에서|에|이|은|는|를|을)?(?:[ 	.,!?~]|$))")),
    # 지점명: 3글자 이상 + 점(가맹점·영업점 같은 일반명사는 제외). 'N호점'도 포함한다.
    # 점 바로 뒤에 이/은/는/을/를/에/도/의/과/와 같은 조사가 붙은 경우(반달점이에요)도 지점명으로 본다. 일반명사(문제점·장점 등)는 제외한다.
    ("branch", re.compile(r"(?<![가-힣])((?!(?:가맹|영업|판매|대리|지|본|각|해당|다른|같은|가까운|이전|마지막|처음|출발)점)"
                          r"(?!(?:문제|차이|유의|공통|시작|기준|개선|변경|쟁|논|관|약|강|단|장|결|허|사각|분기|교차|경유|도착|요|접|종|만|득|감|평)점)"
                          r"[가-힣]{2,8}(?:\s?\d{1,2}호)?점)(?=[이은는을를에도의과와]|(?![가-힣]))")),
]
# 사업자등록번호(3-2-5)는 개인 계좌번호 패턴과 겹쳐 오탐되므로 제외한다.
_NOT_ACCOUNT = re.compile(r"\d{3}-\d{2}-\d{5}")
# 날짜(YYYY-MM-DD 등, 뒤에 시각이 붙어도 날짜 부분만)는 하이픈 3묶음 계좌 패턴과 겹쳐 오탐되므로 제외한다.
_DATE_LIKE = re.compile(r"(?:19|20)\d{2}[-./](?:0?[1-9]|1[0-2])[-./](?:0?[1-9]|[12]\d|3[01])")
# OCR 이 날짜와 시각 사이 공백을 놓쳐 '2026-02-0418:13' 으로 읽으면 날짜+시(時)가 하이픈 3묶음 계좌 패턴에 걸려
# 해지 요청 일시가 통째로 가려진다. 유효한 날짜 + 00~23시 + 바로 뒤 ':분' 모양일 때만 계좌에서 제외한다(콜론이 없으면 계속 가린다).
_DATE_HOUR_GLUED = re.compile(r"(?:19|20)\d{2}[-./](?:0[1-9]|1[0-2])[-./](?:0[1-9]|[12]\d|3[01])(?:[01]\d|2[0-3])")
_MINUTE_AFTER = re.compile(r"[:：•·][0-5]\d")   # OCR 이 콜론을 '•' 로 읽는 경우가 있다(신규 30건 C04)


class ManualMaskRegion(BaseModel):
    """사용자가 직접 지정한 추가 마스킹 영역(OCR 좌표계, 쪽 단위). 자동 규칙이 놓친 개인정보를 가린다."""
    doc_id: str
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]   # (x0, y0, x1, y1)
    note: str = ""                            # 사용자 메모(외부로 보내지 않는다)

    @model_validator(mode="after")
    def _normalize_bbox(self) -> "ManualMaskRegion":
        x0, y0, x1, y1 = self.bbox
        self.bbox = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if self.bbox[0] == self.bbox[2] or self.bbox[1] == self.bbox[3]:
            raise ValueError("마스킹 영역의 면적이 0 입니다")
        return self


def _overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class MaskEvent(BaseModel):
    doc_id: str
    page: int
    kind: str
    length: int
    original_sha256_12: str
    before: str | None = None  # include_raw=True 일 때만
    after: str = MASK_TOKEN
    bboxes: list[tuple[float, float, float, float]] = Field(default_factory=list)


class MaskingReport(BaseModel):
    events: list[MaskEvent] = Field(default_factory=list)
    include_raw: bool = False

    def summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in self.events:
            out[e.kind] = out.get(e.kind, 0) + 1
        return out


# 보이지 않는 문자: 번호 사이에 끼워 패턴을 피하는 데 쓰일 수 있다(OCR 이 내보내는 경우도 있다).
_INVISIBLE = frozenset("​‌‍⁠﻿­᠎")
# NFKC 가 통합하지 않는 유니코드 하이픈·대시류를 ASCII 하이픈으로 본다.
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−﹘﹣－⁃"})


def _normalize_for_match(text: str) -> tuple[str, list[int]]:
    """패턴 매칭용 정규화(NFKC + 보이지 않는 문자 제거 + 대시 통일). 정규화 문자열의 각 위치가
    원문 어느 위치에서 왔는지(origin)를 함께 돌려줘, 찾은 span 을 원문 좌표로 되돌린다."""
    out: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        if ch in _INVISIBLE:
            continue
        for c in unicodedata.normalize("NFKC", ch).translate(_DASHES):
            if c not in _INVISIBLE:
                out.append(c)
                origin.append(i)
    return "".join(out), origin


def _find_spans(raw_text: str) -> list[tuple[str, int, int]]:
    """원문 좌표의 (종류, 시작, 끝) 목록. 매칭은 정규화본에서 하고 span 은 원문으로 환산한다."""
    text, origin = _normalize_for_match(raw_text)
    spans: list[tuple[str, int, int]] = []
    for kind, pat in PATTERNS:
        for m in pat.finditer(text):
            if kind == "account" and (_NOT_ACCOUNT.fullmatch(m.group()) or _DATE_LIKE.fullmatch(m.group())
                                      or (_DATE_HOUR_GLUED.fullmatch(m.group())
                                          and _MINUTE_AFTER.match(text, m.end()))):
                continue
            s, e = (m.start(1), m.end(1)) if pat.groups else (m.start(), m.end())
            if s >= e:
                continue
            s, e = origin[s], origin[e - 1] + 1
            if not any(s < b and a < e for _, a, b in spans):  # 앞선 패턴과 겹치면 건너뜀
                spans.append((kind, s, e))
    for pat in NAME_CONTEXT_PATTERNS:
        for m in pat.finditer(text):
            cand = m.group(1)
            if cand.startswith(_NOT_NAME_PREFIX) or m.group(0).startswith(_NOT_NAME_EXACT):
                continue
            s, e = origin[m.start(1)], origin[m.end(1) - 1] + 1
            if not any(s < b and a < e for _, a, b in spans):
                spans.append(("name", s, e))
    for m in SPEAKER_CONVERSATIONAL.finditer(text):
        cand = m.group(1)
        if cand in _SPEAKER_ROLES or cand.isdigit() or cand.startswith(_NOT_NAME_PREFIX) or not re.search(r"[가-힣A-Za-z]", cand):
            continue
        s, e = origin[m.start(1)], origin[m.end(1) - 1] + 1
        if not any(s < b and a < e for _, a, b in spans):
            spans.append(("name", s, e))
    return sorted(spans, key=lambda x: x[1])


def mask_page(page: OcrPage, report: MaskingReport,
              manual: list[ManualMaskRegion] | None = None) -> tuple[OcrPage, list[tuple[float, float, float, float]]]:
    """마스킹된 OcrPage 와 이미지에서 가릴 bbox 목록을 돌려준다. manual 은 사용자가 지정한 추가 영역이다."""
    text, offsets = page.layout()
    spans = _find_spans(text)
    masked_words = [w.model_copy() for w in page.words]
    boxes: list[tuple[float, float, float, float]] = []
    for kind, s, e in spans:
        idx = [i for i, (a, b) in enumerate(offsets) if a < e and s < b]
        if not idx:
            continue
        bbs = [page.words[i].bbox for i in idx]
        for j, i in enumerate(idx):
            masked_words[i].text = MASK_TOKEN if j == 0 else ""
        original = text[s:e]
        report.events.append(MaskEvent(
            doc_id=page.doc_id, page=page.page, kind=kind, length=len(original),
            original_sha256_12=hashlib.sha256(original.encode()).hexdigest()[:12],
            before=original if report.include_raw else None, bboxes=bbs))
        boxes.extend(bbs)
    # 사용자 지정 영역: 겹치는 단어를 가리고, 영역 자체도 이미지에서 칠한다(OCR 이 못 읽은 글자 대비).
    # 이벤트에 영역 bbox 가 들어가므로 영역이 바뀌면 마스킹 지문이 달라진다.
    for region in sorted((r for r in (manual or []) if r.doc_id == page.doc_id and r.page == page.page),
                         key=lambda r: r.bbox):
        idx = [i for i, w in enumerate(page.words) if _overlaps(w.bbox, region.bbox)]
        original = " ".join(page.words[i].text for i in idx)
        for j, i in enumerate(i for i in idx if masked_words[i].text not in ("", MASK_TOKEN)):
            masked_words[i].text = MASK_TOKEN if j == 0 else ""
        report.events.append(MaskEvent(
            doc_id=page.doc_id, page=page.page, kind="manual", length=len(original),
            original_sha256_12=hashlib.sha256(original.encode()).hexdigest()[:12],
            before=original if report.include_raw else None, bboxes=[region.bbox]))
        boxes.append(region.bbox)
    masked = page.model_copy(update={"words": [w for w in masked_words if w.text != ""]})
    if page.alt_pages:
        # 보조 OCR 엔진이 읽은 같은 쪽도 같은 규칙으로 가린다. 보조 엔진만 찾은 개인정보는 이미지에서도 가리고(박스 합집합),
        # 기본 엔진이 이미 찾은 자리와 겹치는 이벤트는 중복이라 기록하지 않는다(사용자가 보는 마스킹 결과가 두 번 세어지지 않도록).
        known = [b for e in report.events if e.doc_id == page.doc_id and e.page == page.page for b in e.bboxes]
        alts = []
        for alt in page.alt_pages:
            sub = MaskingReport(include_raw=report.include_raw)
            masked_alt, alt_boxes = mask_page(alt, sub, manual)
            alts.append(masked_alt)
            boxes.extend(alt_boxes)
            report.events.extend(e for e in sub.events if not any(_overlaps(b, k) for b in e.bboxes for k in known))
        masked = masked.model_copy(update={"alt_pages": alts})
    return masked, boxes


def mask_image(src: Path, dst: Path, boxes: list[tuple[float, float, float, float]], pad: int = 3) -> None:
    img = Image.open(src).convert("RGB")
    d = ImageDraw.Draw(img)
    for x0, y0, x1, y1 in boxes:
        d.rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad), fill=(0, 0, 0))
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)


def masking_fingerprint(doc_id: str, masked_pages: list[OcrPage], report: MaskingReport) -> str:
    """사용자가 확인하는 '마스킹 결과'의 지문. 마스킹본 텍스트와 마스킹 이벤트(종류·위치·원문 해시)로 만든다.
    확인 후 마스킹 결과가 조금이라도 바뀌면 지문이 달라져 이전 확인은 무효가 된다."""
    pages = sorted((p for p in masked_pages if p.doc_id == doc_id), key=lambda p: p.page)
    events = [(e.page, e.kind, e.length, e.original_sha256_12, [list(b) for b in e.bboxes])
              for e in report.events if e.doc_id == doc_id]
    blob = json.dumps({"pages": [[p.page, p.text] for p in pages], "events": events}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
