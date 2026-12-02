import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydantic_monty import CollectString, Monty, MontyError

LIMITS = {
    "max_feed_duration_secs": 5.0,     # temps CPU max par requête
    "max_memory": 64 * 1024 * 1024,    # 64 Mo de heap
    "max_recursion_depth": 200,
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    with Monty() as pool:              # pool de workers `monty` (sous-processus)
        app.state.pool = pool
        yield


PREFIX = os.environ.get("DOMINO_RUN_HOST_PATH", "").rstrip("/")   # ex. /apps/<id>


class DominoPrefix:
    """Rend l'app indifférente au fait que le proxy Domino retire ou non le préfixe d'URL."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if PREFIX and scope["type"] in ("http", "websocket"):
            path = scope["path"]
            if not (path == PREFIX or path.startswith(PREFIX + "/")):
                path = PREFIX + path               # préfixe retiré par le proxy : on le remet
            scope = {**scope, "path": path, "root_path": PREFIX}
        await self.app(scope, receive, send)


app = FastAPI(title="Monty sandbox", lifespan=lifespan)
app.add_middleware(DominoPrefix)


def _diag(request: Request) -> dict:
    """Ce que l'app voit réellement derrière le proxy Domino."""
    return {
        "path_recu": request.scope["path"],
        "root_path": request.scope.get("root_path", ""),
        "DOMINO_RUN_HOST_PATH": os.environ.get("DOMINO_RUN_HOST_PATH"),
    }


@app.get("/")
def index(request: Request):
    base = request.scope.get("root_path", "")
    return {"service": "monty-sandbox", "docs": f"{base}/docs", "run": f"{base}/run", **_diag(request)}


@app.exception_handler(404)
async def not_found(request: Request, exc):
    return JSONResponse({"detail": "Not Found", **_diag(request)}, status_code=404)


class RunRequest(BaseModel):
    code: str
    inputs: dict[str, Any] | None = None


class RunResponse(BaseModel):
    ok: bool
    result: Any = None
    stdout: str = ""
    error: str | None = None


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/run", response_model=RunResponse)
def run(req: RunRequest):              # `def` => exécuté dans le threadpool
    out = CollectString()
    try:
        # une session neuve par requête : aucun état partagé entre appels
        with app.state.pool.checkout(limits=LIMITS) as session:
            result = session.feed_run(req.code, inputs=req.inputs, print_callback=out)
        return RunResponse(ok=True, result=result, stdout=out.output)
    except MontyError as e:
        return RunResponse(ok=False, stdout=out.output, error=str(e))
