"""타임라인을 캘린더 파일(.ics)로 만든다. 날짜 있는 항목만 종일 일정으로 내보낸다.

같은 입력(타임라인·생성 시각)이면 같은 바이트가 나온다: UID 는 사건 ID+항목 key 의 해시, DTSTAMP 는 스냅샷 생성 시각.
알림 문구에도 "확인 필요"를 유지한다.
"""
import hashlib
from datetime import date, datetime, timedelta, timezone

from refundkeeper.rules.timeline import CONFIRM_MARK, Timeline, TimelineEvent


def _esc(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n"))


def _fold(line: str) -> list[str]:
    """RFC 5545: 75옥텟 초과 줄은 접는다(UTF-8 문자 경계 유지)."""
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode())
        if size + n > (75 if not out else 74):
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    out.append(cur)
    return [out[0]] + [" " + p for p in out[1:]]


def _stamp(created_at: str) -> str:
    dt = datetime.fromisoformat(created_at)
    dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _event_lines(ev: TimelineEvent, case_id: str, stamp: str) -> list[str]:
    day: date = ev.day  # type: ignore[assignment]
    uid = hashlib.sha256(f"{case_id}:{ev.key}".encode()).hexdigest()[:24] + "@refundkeeper.local"
    title = f"{ev.label} [{CONFIRM_MARK}]"
    desc = " ".join(x for x in [ev.note, *ev.assumptions, f"법률 자문이 아니며 {CONFIRM_MARK}."] if x)
    # 종일 일정의 DTEND 는 다음 날. 달력 끝(9999-12-31)에서는 생략한다(RFC 5545: 종료 없는 종일 일정은 하루).
    end = [] if day == date.max else [f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
    return ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{day:%Y%m%d}", *end,
            f"SUMMARY:{_esc(title)}", f"DESCRIPTION:{_esc(desc)}",
            "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-P1D", f"DESCRIPTION:{_esc(title)}", "END:VALARM",
            "END:VEVENT"]


def timeline_to_ics(timeline: Timeline, case_id: str, created_at: str) -> bytes:
    stamp = _stamp(created_at)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//refundkeeper//timeline//KO", "CALSCALE:GREGORIAN"]
    for ev in timeline.events:
        if ev.day is not None:
            lines += _event_lines(ev, case_id, stamp)
    lines.append("END:VCALENDAR")
    return ("\r\n".join(part for line in lines for part in _fold(line)) + "\r\n").encode()
