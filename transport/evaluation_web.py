"""Read-only dashboard and replay routes for committed evaluation artifacts."""

from aiohttp import web

from .config import ROOT

ASSETS = {
    "/evaluation": "evaluation.html",
    "/replay": "replay.html",
    "/evaluation.js": "evaluation.js",
    "/replay.js": "replay.js",
    "/style.css": "style.css",
    "/product.css": "product.css",
    "/product.js": "product.js",
    "/travel-icons.svg": "travel-icons.svg",
}
RESULTS = frozenset((
    "phase3-perception-clean", "phase32/clean", "phase32/assemblyai", "phase32/noise",
    "phase32/numeric-review", "phase4-turns", "phase4-cloud", "phase5-travel", "phase6-grounding",
    "phase6-cloud", "phase6-cloud-summary", "phase7-cloud-summary", "phase7-local", "phase7-tts",
    "phase8-text", "phase8-cloud", "phase8-delivery", "phase81-summary",
    "real-travel-capabilities", "real-travel-normalized", "real-travel-voice", "real-travel-future-check",
))
POLICY = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"


def add_evaluation_routes(app):
    async def asset(request):
        return web.FileResponse(ROOT / "web" / ASSETS[request.path], headers={
            "Content-Security-Policy": POLICY, "Permissions-Policy": "microphone=(), camera=()",
        })

    async def result(request):
        name = request.match_info["name"]
        if name not in RESULTS:
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT / "evaluation/results" / f"{name}.json")

    for path in ASSETS:
        app.router.add_get(path, asset)
    app.router.add_get("/evaluation-data/{name:.+}.json", result)


def replay_app():
    app = web.Application()
    add_evaluation_routes(app)

    async def index(_request):
        raise web.HTTPFound("/replay")

    app.router.add_get("/", index)
    return app
