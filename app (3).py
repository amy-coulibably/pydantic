import os
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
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


# docs_url=None : on désactive le /docs par défaut de FastAPI, qui dépend de cdn.jsdelivr.net
app = FastAPI(title="Monty sandbox", lifespan=lifespan, docs_url=None, redoc_url=None)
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
    return {
        "service": "monty-sandbox",
        "ui": f"{base}/ui",
        "docs": f"{base}/docs",
        "run": f"{base}/run",
        "swagger_local": SWAGGER_DIR is not None,
        **_diag(request),
    }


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


# --------------------------------------------------------------------------
# Pages web sans aucune ressource externe (ni CDN, ni script inline)
# Toutes les URL sont relatives : elles fonctionnent quel que soit le préfixe.
# --------------------------------------------------------------------------
SWAGGER_FILES = ("swagger-ui-bundle.js", "swagger-ui.css")


def _find_swagger() -> Path | None:
    """Cherche Swagger UI en local : dossier static/ du projet, sinon paquet fastapi-offline."""
    candidates = [Path(__file__).parent / "static"]
    try:
        import fastapi_offline
        candidates.append(Path(fastapi_offline.__file__).parent / "static")
    except ImportError:
        pass
    for d in candidates:
        if all((d / f).is_file() for f in SWAGGER_FILES):
            return d
    return None


SWAGGER_DIR = _find_swagger()

UI_HTML = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Monty sandbox</title>
<link rel="stylesheet" href="ui.css"></head><body>
<h1>Monty sandbox</h1>
<p id="note"></p>
<label for="code">Code Python</label>
<textarea id="code" rows="10" spellcheck="false">print("bonjour")
sum(x * x for x in data)</textarea>
<label for="inputs">Inputs (JSON)</label>
<textarea id="inputs" rows="2" spellcheck="false">{"data": [1, 2, 3]}</textarea>
<button id="go">Exécuter</button>
<pre id="out">Résultat ici.</pre>
<p><a href="docs">Swagger</a> · <a href="openapi.json">openapi.json</a> · <a href="health">health</a></p>
<script src="ui.js"></script>
</body></html>"""

UI_CSS = """body{font-family:system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem}
textarea,pre{width:100%;box-sizing:border-box;font-family:ui-monospace,monospace;font-size:14px}
label{display:block;margin:.8rem 0 .2rem;font-weight:600}
button{margin:.8rem 0;padding:.5rem 1.2rem;font-size:15px}
pre{background:#f4f4f4;padding:1rem;white-space:pre-wrap;min-height:4rem}"""

UI_JS = """document.getElementById("go").addEventListener("click", async () => {
  const out = document.getElementById("out");
  out.textContent = "Exécution…";
  try {
    const raw = document.getElementById("inputs").value.trim();
    const body = { code: document.getElementById("code").value, inputs: raw ? JSON.parse(raw) : null };
    const r = await fetch("run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const text = await r.text();
    try { out.textContent = "HTTP " + r.status + "\\n" + JSON.stringify(JSON.parse(text), null, 2); }
    catch { out.textContent = "HTTP " + r.status + "\\n" + text; }
  } catch (e) { out.textContent = "Erreur : " + e; }
});"""

DOCS_HTML = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Monty sandbox - Swagger</title>
<link rel="stylesheet" href="docs-assets/swagger-ui.css"></head><body>
<div id="swagger-ui"><p style="font-family:sans-serif;padding:2rem">Chargement de Swagger…
si ce message reste affiché, le script n'a pas pu s'exécuter : utilisez <a href="ui">la page de test</a>.</p></div>
<script src="docs-assets/swagger-ui-bundle.js"></script>
<script src="docs-assets/init.js"></script>
</body></html>"""

DOCS_INIT_JS = """window.ui = SwaggerUIBundle({
  url: "openapi.json",
  dom_id: "#swagger-ui",
  presets: [SwaggerUIBundle.presets.apis, SwaggerUIBundle.SwaggerUIStandalonePreset],
  layout: "BaseLayout",
  deepLinking: true
});"""


@app.get("/ui", include_in_schema=False)
def ui():
    return HTMLResponse(UI_HTML)


@app.get("/ui.css", include_in_schema=False)
def ui_css():
    return Response(UI_CSS, media_type="text/css")


@app.get("/ui.js", include_in_schema=False)
def ui_js():
    return Response(UI_JS, media_type="application/javascript")


@app.get("/docs", include_in_schema=False)
def docs():
    if SWAGGER_DIR is None:      # Swagger absent : la page de test, jamais une page blanche
        note = "<p><b>Swagger UI n'est pas installé en local</b> (voir static/ ou fastapi-offline).</p>"
        return HTMLResponse(UI_HTML.replace('<p id="note"></p>', note))
    return HTMLResponse(DOCS_HTML)


@app.get("/docs-assets/init.js", include_in_schema=False)
def docs_init():
    return Response(DOCS_INIT_JS, media_type="application/javascript")


@app.get("/docs-assets/{name}", include_in_schema=False)
def docs_asset(name: str):
    if SWAGGER_DIR is None or name not in SWAGGER_FILES:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return FileResponse(SWAGGER_DIR / name)
