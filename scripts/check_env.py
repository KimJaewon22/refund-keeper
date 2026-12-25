"""환불지기 실행 환경을 점검해 한국어로 보고한다.

네트워크 요청과 모델 호출은 하지 않는다. 이 PC 안의 Python 버전, 패키지, 선택 의존성(OCR), 포트만 확인한다.
필수 항목이 하나라도 부족하면 종료 코드 1, 선택 항목만 부족하면 0으로 끝난다.
사용법: uv run --no-sync python -X utf8 scripts/check_env.py
"""
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST, PORT = "127.0.0.1", 8000   # src/refundkeeper/api/__main__.py 의 고정 주소
MIN_PYTHON = (3, 12)             # pyproject.toml requires-python

# (import 이름, 배포 이름) — pyproject.toml 의 필수 의존성
REQUIRED = [
    ("pydantic", "pydantic"), ("pydantic_settings", "pydantic-settings"), ("fastapi", "fastapi"),
    ("yaml", "pyyaml"), ("holidays", "holidays"), ("dateutil", "python-dateutil"), ("PIL", "pillow"),
    ("langgraph", "langgraph"), ("langgraph.checkpoint.sqlite", "langgraph-checkpoint-sqlite"),
    ("sqlalchemy", "sqlalchemy"), ("psycopg", "psycopg"), ("uvicorn", "uvicorn"), ("httpx", "httpx"),
]
DEV = [("pytest", "pytest"), ("hypothesis", "hypothesis")]

results: list[tuple[str, str, str]] = []   # (등급, 항목, 설명)


def add(level: str, name: str, detail: str) -> None:
    results.append((level, name, detail))


def has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def version_of(dist: str) -> str:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return "버전 확인 불가"


def check_python() -> None:
    current = sys.version_info[:3]
    text = ".".join(map(str, current))
    if current[:2] >= MIN_PYTHON:
        add("OK", "Python", f"{text} (필요: {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 이상)")
    else:
        add("필수", "Python", f"{text} — {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 이상이 필요합니다. `uv sync --locked --python 3.12`")
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    if in_venv:
        add("OK", "가상환경", sys.prefix)
    else:
        add("주의", "가상환경", "가상환경 밖에서 실행 중입니다. `uv sync --locked --python 3.12` 후 `uv run --no-sync`로 실행하세요.")
    if os.environ.get("PYTHONUTF8") != "1" and not sys.flags.utf8_mode:
        add("주의", "UTF-8", "한글이 깨지면 `PYTHONUTF8=1` 또는 `python -X utf8`을 쓰세요.")


def check_packages() -> None:
    missing = [dist for mod, dist in REQUIRED if not has_module(mod)]
    if missing:
        add("필수", "필수 패키지", f"없음: {', '.join(missing)} — `uv sync --locked --python 3.12`")
    else:
        add("OK", "필수 패키지", f"{len(REQUIRED)}개 모두 설치됨 (fastapi {version_of('fastapi')}, uvicorn {version_of('uvicorn')})")
    if has_module("refundkeeper"):
        add("OK", "refundkeeper", "가져올 수 있음")
    else:
        add("필수", "refundkeeper", "프로젝트 패키지를 찾지 못했습니다. 저장소 루트에서 `uv sync --locked --python 3.12`를 실행하세요.")
    dev_missing = [dist for mod, dist in DEV if not has_module(mod)]
    if dev_missing:
        add("선택", "개발 의존성", f"없음: {', '.join(dev_missing)} (pytest·평가를 돌릴 때만 필요)")
    else:
        add("OK", "개발 의존성", "pytest, hypothesis 설치됨")


def check_files() -> None:
    for rel in ("pyproject.toml", "uv.lock", "src/refundkeeper/api/__main__.py"):
        if not (ROOT / rel).exists():
            add("필수", rel, "파일이 없습니다. 저장소 루트의 압축을 올바르게 풀었는지 확인하세요.")
    env_file = ROOT / ".env"
    if env_file.exists():
        add("OK", ".env", "있음 (값은 읽지 않습니다)")
    else:
        add("선택", ".env", "없음. 필요하면 `.env.example`을 복사해 채우세요(가상 대역 시연에는 불필요).")


def check_ocr() -> None:
    """OCR은 실제 AI 체험(내 자료로 시작하기)에만 필요하다. 가상 대역 시연에는 필요 없다."""
    if sys.platform == "win32":
        if has_module("winrt.windows.media.ocr"):
            add("OK", "Windows OCR 패키지", "winrt 설치됨 (한국어 언어팩은 Windows 설정에서 따로 확인)")
        else:
            add("선택", "Windows OCR 패키지", "없음 — `uv sync --extra ocr-windows`")
    else:
        add("선택", "Windows OCR", "Windows가 아니라 건너뜁니다.")
    cmd = os.environ.get("RK_TESSERACT_CMD") or shutil.which("tesseract")
    default_path = Path("C:/Program Files/Tesseract-OCR/tesseract.exe")
    if not cmd and default_path.exists():
        cmd = str(default_path)
    py_ok = has_module("pytesseract")
    if cmd and Path(cmd).exists() or (cmd and shutil.which(cmd)):
        add("OK", "tesseract 실행 파일", cmd)
    else:
        add("선택", "tesseract 실행 파일", "찾지 못했습니다(Windows OCR을 쓰면 없어도 됩니다). 경로는 RK_TESSERACT_CMD로 지정합니다.")
    if py_ok:
        add("OK", "pytesseract", f"설치됨 ({version_of('pytesseract')})")
    else:
        add("선택", "pytesseract", "없음 — `uv sync --extra ocr-tesseract` (tesseract를 쓸 때만)")
    tessdata = os.environ.get("RK_TESSDATA")
    local_data = ROOT / ".refundkeeper" / "tessdata"
    if not tessdata and (local_data / "kor.traineddata").is_file():
        tessdata = str(local_data)
    if tessdata:
        kor = Path(tessdata) / "kor.traineddata"
        add("OK" if kor.exists() else "주의", "RK_TESSDATA", f"{tessdata} — kor.traineddata {'있음' if kor.exists() else '없음'}")
    if cmd and (Path(cmd).exists() or shutil.which(cmd)):
        try:
            args = [cmd, "--list-langs"] + (["--tessdata-dir", tessdata] if tessdata else [])
            languages = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                       timeout=5, check=True).stdout.splitlines()
            has_korean = "kor" in [line.strip() for line in languages]
            add("OK" if has_korean else "선택", "Tesseract 한국어 언어 데이터",
                "설치됨" if has_korean else "없음 — 보조 OCR을 사용하려면 kor.traineddata를 설치하세요.")
        except (OSError, subprocess.SubprocessError):
            add("선택", "Tesseract 한국어 언어 데이터", "실행 확인 실패 — Windows OCR로 진행할 수 있습니다.")


def check_other_tools() -> None:
    if shutil.which("uv"):
        add("OK", "uv", "PATH에서 찾음")
    else:
        add("주의", "uv", "PATH에 없습니다. README는 uv 사용을 안내합니다. 직접 pip를 쓰는 경우는 무시해도 됩니다.")
    # 선택 기능: 설치 여부만 보고 실행하지 않는다(모델·구독 호출 없음).
    for exe, label in (("ollama", "Ollama(로컬 AI 추출)"), ("codex", "Codex CLI(구독 AI 추출)"), ("claude", "Claude Code CLI(구독 AI 추출)")):
        path = shutil.which(exe)
        add("OK" if path else "선택", label, path or "설치되지 않음 (가상 대역 시연에는 불필요)")


def check_port() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((HOST, PORT))   # 바인드만 시도한다. 외부로 나가는 연결은 없다.
    except OSError:
        add("필수", f"포트 {PORT}", f"{HOST}:{PORT}를 이미 다른 프로그램이 쓰고 있습니다. 그 프로그램을 끄거나 이미 실행 중인 환불지기를 확인하세요.")
    else:
        add("OK", f"포트 {PORT}", f"{HOST}:{PORT} 사용 가능")
    finally:
        sock.close()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    check_python()
    check_packages()
    check_files()
    check_ocr()
    check_other_tools()
    check_port()
    print("환불지기 환경 점검 (네트워크·모델 호출 없음)")
    print("=" * 60)
    for level, name, detail in results:
        print(f"[{level:^4}] {name}: {detail}")
    required = [r for r in results if r[0] == "필수"]
    print("=" * 60)
    if required:
        print(f"필수 항목 {len(required)}개가 부족합니다. 위 [필수] 안내를 먼저 해결하세요.")
        return 1
    print("필수 항목은 모두 통과했습니다. [선택]·[주의]는 해당 기능을 쓸 때만 해결하면 됩니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
