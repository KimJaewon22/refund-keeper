"""환불지기를 이 PC의 루프백 주소에만 연다."""
import uvicorn


if __name__ == "__main__":
    uvicorn.run("refundkeeper.api.main:app", host="127.0.0.1", port=8000, proxy_headers=False)
