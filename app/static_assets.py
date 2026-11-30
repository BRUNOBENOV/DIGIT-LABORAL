"""Cache and compress public static assets only; never authenticated HTML/API."""
from urllib.parse import parse_qs

from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles


class VersionedStaticFiles(StaticFiles):
    def __init__(self, *, version: str, **kwargs):
        super().__init__(**kwargs)
        self.version = version

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            version = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("v", [""])[0]
            # Revalidate unversioned or old URLs. A new app version gets a new URL.
            current = version == self.version or version.startswith(self.version + "-")
            response.headers["Cache-Control"] = "public, max-age=3600" if current else "public, max-age=0, must-revalidate"
        return response


def static_asset_app(files):
    compressed = GZipMiddleware(files, minimum_size=1024, compresslevel=5)

    async def app(scope, receive, send):
        # Images and already-compressed font formats do not benefit from gzip.
        path = scope.get("path", "").lower()
        target = compressed if path.endswith((".css", ".js", ".svg", ".json", ".txt")) else files
        await target(scope, receive, send)

    return app
