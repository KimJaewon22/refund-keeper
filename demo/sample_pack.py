"""직접 업로드용 합성 증빙. python -m demo.sample_pack [출력 폴더]"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from demo.synth_evidence import find_font

INK = "#14283D"
MUTED = "#445C70"
TEAL = "#056B62"
WHITE = "#FFFFFF"
SAMPLE = "환불지기  /  가상 증빙     실제 결제·계약 효력 없음"


def sheet(path, index, title, company, rows, footer, *, receipt=False, chat=False):
    width = 820 if receipt else 1080
    step = 142 if chat else 94
    height = 430 + step * len(rows)
    image = Image.new("RGB", (width, height), "#EDF3F6" if chat else WHITE)
    draw = ImageDraw.Draw(image)
    font = find_font()

    def text(x, y, value, size=32, color=INK, align="la"):
        face = ImageFont.truetype(font, size)
        box = draw.textbbox((x, y), value, font=face, anchor=align)
        if box[0] < 0 or box[2] > width - 12:
            raise ValueError(value)
        draw.text((x, y), value, font=face, fill=color, anchor=align)

    draw.rectangle((0, 0, width, 85), fill=INK)
    text(52, 24, SAMPLE, 24, WHITE)
    text(width - 52, 24, index, 24, WHITE, "ra")
    text(52, 128, title, 47)
    text(54, 205, company, 28, TEAL)
    for i, (label, value) in enumerate(rows):
        y = 278 + step * i
        if chat:
            left = 54 if label.startswith("데스크") else 174
            text(left, y, label, 24, MUTED)
            draw.rounded_rectangle((left, y + 42, left + 844, y + 114), radius=18,
                                   fill=WHITE if left == 54 else "#C8F1E5")
            text(left + 20, y + 55, value, 30)
        else:
            if receipt:
                for x in range(54, width - 56, 18):
                    draw.line((x, y, x + 8, y), "#97A7B2", 2)
            else:
                draw.line((54, y, width - 54, y), "#CCD5DC", 2)
            text(54, y + 23, label, 28, MUTED)
            text(width - 54, y + 20, value, 32, INK, "ra")
    draw.line((54, height - 141, width - 54, height - 141), TEAL, 3)
    text(54, height - 105, footer, 26, MUTED)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def build(folder):
    folder = Path(folder)
    for code, company, product, dates, plan, price, paid, day, when in [
        ("gym", "가상한강 헬스장", "평일 자유이용 회원권", "2026.01.05 ~ 2026.04.04",
         "총 90일", "360,000원", "300,000원", "2026.01.02", "2026.02.10"),
        ("pt", "가상나무 피트니스", "개인 PT 20회", "2026.01.05 ~ 2026.06.30",
         "총 20회", "400,000원", "300,000원", "2026.01.02", "2026.02.10"),
        ("academy", "가상여울 학원", "기초 드로잉 대면 교습", "2026.01.18 ~ 2026.02.14",
         "총 20시간", "372,000원", "372,000원", "2026.01.16", "2026.01.26"),
    ]:
        dest = folder / code
        academy = code == "academy"
        sheet(dest / "01_contract.png", "01", "수강 신청서" if academy else "회원 이용계약서",
              company, [("등록일", day), ("신청인", "윤가상"), ("연락처", "010-0000-4321"),
                        ("등록 상품", product), ("교습 기간" if academy else "이용 기간", dates),
                        ("총 교습시간" if academy else "이용 조건", plan), ("정상가", price),
                        ("계약 금액", paid)], "계약서  1 / 1     |     본인만 이용할 수 있습니다.")
        sheet(dest / "02_receipt.png", "02", "카드 매출전표", company,
              [("거래 구분", "일시불 승인"), ("결제 일시", day + "  15:42"),
               ("카드 번호", "0000-****-****-4321"), ("공급가액", "372,000원" if academy else "272,727원"),
               ("부가세", "0원" if academy else "27,273원"), ("실결제액", paid),
               ("승인번호", "00000001")], "고객 보관용  /  재출력", receipt=True)
        sheet(dest / "03_notice.png", "03", "상담 메시지", company + "   /   " + when,
              [("윤가상   13:21", "안녕하세요. 다음 달부터 근무지가 바뀌어요."),
               ("데스크   13:23", "일정 변경과 환불 중 어떤 쪽을 원하시나요?"),
               ("윤가상   13:25" if academy else "윤가상   14:30",
                "오늘 수강을 포기할게요. 환불 부탁드립니다." if academy else
                "오늘 날짜로 계약 해지와 환불을 요청합니다.")],
              "대화 종료   ·   읽음 시점은 표시되지 않습니다.", chat=True)
        if academy:
            logs = [(f"2026.01.{day_no:02d}", "09:00 ~ 10:00     출석") for day_no in (19, 20, 21, 22, 23, 26)]
            logs.append(("출석 교습시간 합계", "6시간"))
        elif code == "pt":
            logs = [(f"2026.01.{day_no:02d}", f"{i}회차   수업 완료") for i, day_no in enumerate((5, 9, 14, 21, 28), 1)]
            logs.extend([("2026.02.05", "예약 취소"), ("이용 완료 횟수", "5회")])
        else:
            logs = [("최초 출입일", "2026.01.05"), ("최근 출입일", "2026.01.29"), ("방문 횟수", "11회")]
        sheet(dest / "04_log.png", "04", "출석부" if academy else "이용 내역", company, logs,
              "윤가상   /   " + product)
        if code == "gym":
            sheet(dest / "05_reply.png", "05", "상담 메시지", company + "   /   2026.02.11",
                  [("데스크   09:30", "어제 보내신 해지 요청을 접수했습니다."),
                   ("데스크   09:34", "환불 예정 금액은 122,000원입니다."),
                   ("윤가상   09:36", "사용분을 어떤 단가로 계산하셨나요?")],
                  "마지막 메시지를 아직 읽지 않았습니다.", chat=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("demo/out/samples"))
