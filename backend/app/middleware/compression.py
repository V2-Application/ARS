"""
Response compression for the whole API.

Answers of 2 KB and more go gzip-compressed to browsers that accept it (JSON
shrinks ~10×: a 19 MB report is ~1.7 MB on the wire). Starlette's GZipMiddleware
(1.x) already:
  * leaves an answer alone when the endpoint set Content-Encoding itself
    (MSA Option Status packs its own cached answer once),
  * skips event streams and content that is packed already (zip, gzip, images,
    video, fonts) — here also Excel and PDF downloads,
  * flushes every chunk of a streamed answer (progress streams keep flowing),
  * packs big bodies on a worker thread, not on the event loop.
"""
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

MINIMUM_SIZE = 2048
LEVEL = 5
SKIP_TYPES = DEFAULT_EXCLUDED_CONTENT_TYPES + (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/pdf",
)


def add_compression(app) -> None:
    """Add it last, so it is the outermost middleware."""
    app.add_middleware(GZipMiddleware, minimum_size=MINIMUM_SIZE, compresslevel=LEVEL,
                       exclude_content_types=SKIP_TYPES)
