import logging
import time
import uuid
from contextlib import asynccontextmanager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)

from fastapi import FastAPI, Request, Response

from app.config import get_settings
from app.store import init_store
from app.routers.tools import router as tools_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_store(settings.store_backend)
    logger.info("Store backend: %s", settings.store_backend)
    yield


app = FastAPI(
    title="Mention Monitor",
    description=(
        "Agent-orchestrated media monitoring tools. "
        "The agent plans queries from a target profile, calls search_mentions, "
        "verifies results, then commits verified mentions via commit_mentions. "
        "Intended agent loop: search → filter_new → verify (agent) → commit → list."
    ),
    version="2.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def log_requests(request: Request, call_next) -> Response:
    req_id = uuid.uuid4().hex[:8]

    body = await request.body()
    logger.info(
        "[%s] → %s %s  body=%s",
        req_id,
        request.method,
        request.url.path,
        body.decode(errors="replace")[:500] if body else "",
    )

    async def receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(request.scope, receive)

    t0 = time.perf_counter()
    response: Response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    log = logger.warning if response.status_code >= 400 else logger.info
    log(
        "[%s] ← %s %s %d  (%.0fms)",
        req_id,
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
    )
    return response


@app.get("/health", operation_id="health_check", summary="Health check")
def health_check():
    return {"status": "ok"}


app.include_router(tools_router)
