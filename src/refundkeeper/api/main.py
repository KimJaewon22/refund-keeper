from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from refundkeeper.api.demo import DemoService, check_cli_models, cli_status, router, uploads_router, web_options
from refundkeeper.api.industry import router as industry_router
from refundkeeper.config import Settings
from refundkeeper.graph.checkpoints import open_checkpoint_saver, scrub_upload_ocr
from refundkeeper.persistence import CaseStore


def create_app(directory: Path | None = None, settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings()
        app.state.cli_enabled = config.cli_enabled
        work = (directory or Path(".refundkeeper")).resolve()
        work.mkdir(parents=True, exist_ok=True)
        store = CaseStore(config.database_url)
        with open_checkpoint_saver(work / "checkpoints.sqlite3") as saver:
            try:
                scrub_upload_ocr(saver)
                app.state.demo = DemoService(work, store, config, saver)
                try:
                    yield
                finally:
                    app.state.demo.supervisor.close()
            finally:
                store.engine.dispose()

    app = FastAPI(title="환불지기 API", lifespan=lifespan)

    @app.middleware("http")
    async def local_subscription_only(request: Request, call_next):
        if getattr(request.app.state, "cli_enabled", False):
            loopback = {"127.0.0.1", "localhost", "::1"}
            origin = request.headers.get("origin")
            local = (request.client and request.client.host in loopback and request.url.hostname in loopback
                     and (origin is None or origin == f"{request.url.scheme}://{request.url.netloc}"))
            if not local:
                return JSONResponse({"detail": "구독 CLI 모드는 이 PC의 같은 로컬 주소에서만 사용할 수 있습니다."},
                                    status_code=403)
        return await call_next(request)

    app.include_router(router)
    app.include_router(uploads_router)
    app.include_router(industry_router)
    hagwon_settings = settings or Settings()
    if hagwon_settings.hagwon_enabled:   # 꺼져 있으면 학원 경로 자체가 없다(독립 비활성화)
        from refundkeeper.api.hagwon import make_hagwon_router
        app.include_router(make_hagwon_router(hagwon_settings))
    app.add_api_route("/health", health)
    app.add_api_route("/demo/options", web_options)
    app.add_api_route("/demo/cli-status", cli_status, methods=["GET"])
    app.add_api_route("/demo/cli-status/check-models", check_cli_models, methods=["POST"])
    web = Path(__file__).with_name("web")
    app.mount("/preview", StaticFiles(directory=web, html=True), name="preview")
    app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


def health() -> dict[str, str]:
    return {"status": "ok"}


app = create_app()
