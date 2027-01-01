"""HTTP API for the search screen."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import AfterValidator, BaseModel, Field

from . import __version__, db, export, fetch, indexer, jobs
from .search import MAX_LIMIT, BadQuery, Filters, norm_exts, search

ORIGINS_ENV = "FILESCOUR_CORS_ORIGINS"
HOSTS_ENV = "FILESCOUR_ALLOWED_HOSTS"
DEFAULT_HOSTS = "localhost,127.0.0.1,[::1]"

# The largest PostgreSQL bigint, the column type of every id and size the queries compare with, and the largest
# OFFSET. A bigger number is refused with 422 instead of failing in PostgreSQL.
PG_BIGINT_MAX = 2**63 - 1


def _no_nul(value: str) -> str:
    # PostgreSQL text cannot hold NUL (0x00), and no file path holds one: such a value is refused with 422.
    if "\x00" in value:
        raise ValueError("cannot hold a NUL character (0x00)")
    return value


Text = Annotated[str, AfterValidator(_no_nul)]
RootId = Annotated[int, PathParam(le=PG_BIGINT_MAX)]


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    with db.connect() as conn:
        db.init_schema(conn)
    yield


app = FastAPI(title="filescour", version=__version__, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get(ORIGINS_ENV, "http://localhost:3000").split(","),
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)


def _host_name(header: str) -> str:
    """The host of a Host header, without its port: [::1]:8000 gives [::1], localhost:8000 gives localhost."""
    host = header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end > 0 else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


@app.middleware("http")
async def only_known_host_names(request, call_next):
    # A web page cannot read this API across origins (see CORS above), but DNS rebinding gets round that: a page
    # at http://evil.example:8000 has its name point at 127.0.0.1, and its own scripts then read /search and every
    # matching line of the indexed files as same-origin. Such a request still names evil.example in its Host
    # header, so a host outside FILESCOUR_ALLOWED_HOSTS is refused before any query runs.
    allowed = {h.strip().lower() for h in os.environ.get(HOSTS_ENV, DEFAULT_HOSTS).split(",") if h.strip()}
    if _host_name(request.headers.get("host", "")) not in allowed:
        return PlainTextResponse(
            f"Host not allowed. Add it to {HOSTS_ENV} (a comma-separated list) to use the API under that name.",
            status_code=400,
        )
    return await call_next(request)


class RootIn(BaseModel):
    path: Text
    extract_unknown: bool = False


class FetchIn(BaseModel):
    paths: list[Text] = Field(min_length=1, max_length=MAX_LIMIT)
    mode: Literal["temporary", "keep"] = "temporary"


def _filters(
    folder: Text | None = None,
    ext: list[Text] = Query(default=[]),
    min_size: int | None = Query(default=None, ge=0, le=PG_BIGINT_MAX),
    max_size: int | None = Query(default=None, ge=0, le=PG_BIGINT_MAX),
    modified_after: datetime | None = None,
    modified_before: datetime | None = None,
    source: Literal["file", "pdf", "doc", "ocr", "none"] | None = None,
    cloud: Literal["local", "online", "unknown"] | None = None,
) -> Filters:
    return Filters(folder=folder or None, exts=norm_exts(ext),
                   min_size=min_size, max_size=max_size,
                   modified_after=modified_after,
                   modified_before=modified_before, source=source, cloud=cloud)


Sort = Literal["path", "-path", "name", "-name", "size", "-size", "modified", "-modified"]


def _run(conn, q, mode, filters, ignore_case, limit, sort, offset):
    try:
        return search(conn, q, mode, filters, ignore_case, limit, sort, offset)
    except BadQuery as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


ROOT_COUNTS = (
    "SELECT r.id, r.path, r.extract_unknown, "
    "count(f.id) FILTER (WHERE f.parent_id IS NULL), "
    "count(f.id) FILTER (WHERE f.parent_id IS NULL AND f.cloud = 'online'), "
    "count(f.id) FILTER (WHERE f.parent_id IS NULL AND f.cloud = 'unknown'), "
    "count(f.id) FILTER (WHERE f.parent_id IS NOT NULL), "
    "coalesce(sum(f.size) FILTER (WHERE f.parent_id IS NULL), 0)::bigint FROM roots r "
    "LEFT JOIN files f ON f.root_id = r.id"
)


def _root(row):
    # bytes is the size of the files on the disk, a zip at its own size, its entries not again.
    i, p, x, n, on, un, z, b = row
    return {"id": i, "path": p, "extract_unknown": x, "files": n,
            "online": on, "unknown": un, "zip_entries": z, "bytes": b}


@app.get("/roots")
def list_roots(conn=Depends(get_conn)):
    rows = conn.execute(ROOT_COUNTS + " GROUP BY r.id ORDER BY r.id").fetchall()
    return [_root(row) for row in rows]


@app.get("/roots/{root_id}")
def get_root(root_id: RootId, conn=Depends(get_conn)):
    row = conn.execute(ROOT_COUNTS + " WHERE r.id = %s GROUP BY r.id", (root_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"no folder with id {root_id}")
    return _root(row)


@app.get("/roots/{root_id}/extensions")
def root_extensions(root_id: RootId, conn=Depends(get_conn)):
    # The file endings of 1 folder, for the ext filter of /search: the most files 1st, then A to Z. Zip entries count,
    # since /search finds them too. A file with no ending has "" as its ext.
    if conn.execute("SELECT 1 FROM roots WHERE id = %s", (root_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"no folder with id {root_id}")
    rows = conn.execute(
        "SELECT ext, count(*), coalesce(sum(size), 0) FROM files WHERE root_id = %s"
        " GROUP BY ext ORDER BY count(*) DESC, ext",
        (root_id,),
    ).fetchall()
    return [{"ext": e, "files": n, "bytes": b} for e, n, b in rows]


@app.get("/roots/{root_id}/largest")
def root_largest(
    root_id: RootId,
    limit: int = Query(10, ge=1, le=MAX_LIMIT),
    ext: list[Text] = Query(default=[]),
    min_size: int = Query(0, ge=0, le=PG_BIGINT_MAX),
    conn=Depends(get_conn),
):
    # The biggest files of 1 folder, such as to free space: the most bytes 1st, then by path. A zip counts as 1 file
    # here, at its own size, since its entries take no space of their own on the disk. ?ext= keeps only those
    # endings, written as for /search (repeatable or comma-separated, dots and case do not matter). ?min_size= keeps
    # only files of at least that many bytes.
    return _root_files(conn, root_id, limit, ext, min_size, "size DESC, path")


@app.get("/roots/{root_id}/newest")
def root_newest(
    root_id: RootId,
    limit: int = Query(10, ge=1, le=MAX_LIMIT),
    ext: list[Text] = Query(default=[]),
    min_size: int = Query(0, ge=0, le=PG_BIGINT_MAX),
    conn=Depends(get_conn),
):
    # The files of 1 folder changed last, such as to find what was just saved: the newest mtime 1st, then by path.
    # It takes the rows, the limit, the ?ext=, the ?min_size= of /largest, such as the newest files of 100 MB or more.
    return _root_files(conn, root_id, limit, ext, min_size, "mtime DESC, path")


def _root_files(conn, root_id, limit, ext, min_size, order):
    # The files on the disk of 1 folder (not zip entries), in order, for /largest and /newest.
    if conn.execute("SELECT 1 FROM roots WHERE id = %s", (root_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"no folder with id {root_id}")
    exts = list(norm_exts(ext))
    rows = conn.execute(
        "SELECT path, size, mtime, cloud FROM files WHERE root_id = %s AND parent_id IS NULL AND size >= %s"
        + (" AND ext = ANY(%s)" if exts else "")
        + f" ORDER BY {order} LIMIT %s",
        (root_id, min_size, exts, limit) if exts else (root_id, min_size, limit),
    ).fetchall()
    return [{"path": p, "size": s, "mtime": m.isoformat(), "cloud": c} for p, s, m, c in rows]


@app.post("/roots", status_code=201)
def create_root(body: RootIn, response: Response, conn=Depends(get_conn)):
    # A folder that is already in the index keeps its id and takes the new extract_unknown. It answers 200 with
    # "created": false, such that a client can tell it from a new folder (201).
    known = conn.execute(
        "SELECT 1 FROM roots WHERE path = %s", (os.path.realpath(body.path),)
    ).fetchone()
    try:
        root_id = indexer.add_root(conn, body.path, body.extract_unknown)
    except NotADirectoryError as exc:
        raise HTTPException(status_code=422, detail=f"not a folder: {exc}") from exc
    if known:
        response.status_code = 200
    return {"id": root_id, "created": not known}


@app.delete("/roots/{root_id}", status_code=204)
def delete_root(root_id: RootId, conn=Depends(get_conn)):
    gone = conn.execute("DELETE FROM roots WHERE id = %s", (root_id,)).rowcount
    if not gone:
        raise HTTPException(status_code=404, detail=f"no folder with id {root_id}")


@app.post("/roots/{root_id}/scan")
def scan(root_id: RootId, conn=Depends(get_conn)):
    try:
        result = indexer.scan_root(conn, root_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return result.__dict__


def _check_root(conn, root):
    # ?root=ID of the /jobs endpoints: an id with no folder gives 404, as GET /roots/{id} does.
    if root is not None and conn.execute("SELECT 1 FROM roots WHERE id = %s", (root,)).fetchone() is None:
        raise HTTPException(status_code=404, detail=f"no folder with id {root}")


@app.get("/jobs")
def job_summary(root: int | None = Query(default=None, le=PG_BIGINT_MAX), conn=Depends(get_conn)):
    # With ?root=ID, only the jobs of that folder's files. no_ocr counts the images and scanned PDFs left unread
    # because tesseract or pdftoppm is not on PATH: their jobs count as skipped.
    _check_root(conn, root)
    return jobs.summary(conn, root) | {"no_ocr": jobs.no_ocr(conn, root)}


@app.get("/jobs/failed")
def failed_jobs(
    limit: int = Query(default=100, ge=1, le=1000),
    root: int | None = Query(default=None, le=PG_BIGINT_MAX),
    conn=Depends(get_conn),
):
    # ?root=ID lists only the failed jobs of that folder's files, as for GET /jobs.
    _check_root(conn, root)
    return jobs.failed(conn, limit, root)


@app.post("/jobs/failed/retry")
def retry_failed_jobs(root: int | None = Query(default=None, le=PG_BIGINT_MAX), conn=Depends(get_conn)):
    # ?root=ID queues again only the failed jobs of that folder's files, such as after fixing the files of 1 folder.
    _check_root(conn, root)
    return {"requeued": jobs.retry_failed(conn, root)}


@app.post("/jobs/run")
def run_jobs(limit: int = Query(default=100, ge=1, le=10_000), conn=Depends(get_conn)):
    return {**jobs.run_counts(conn, limit), **jobs.summary(conn), "no_ocr": jobs.no_ocr(conn)}


@app.get("/fetch")
def fetch_summary(conn=Depends(get_conn)):
    return fetch.summary(conn)


@app.post("/fetch")
def fetch_request(body: FetchIn, conn=Depends(get_conn)):
    return fetch.request(conn, body.paths, body.mode).__dict__


@app.post("/fetch/run")
def fetch_run(
    limit: int = Query(default=100, ge=1, le=MAX_LIMIT),
    free_floor_mb: int | None = Query(default=None, ge=0),
    max_file_mb: int | None = Query(default=None, ge=0),
    wait_seconds: int | None = Query(default=None, ge=0),
    conn=Depends(get_conn),
):
    try:
        lim = fetch.limits(free_floor_mb=free_floor_mb, max_file_mb=max_file_mb,
                           wait_seconds=wait_seconds)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        result = fetch.run(conn, limit=limit, lim=lim)
    except fetch.FetchUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result.__dict__ | {"totals": fetch.summary(conn)}


@app.get("/search")
def do_search(
    q: Text = "",
    mode: Literal["name", "path", "regex", "words"] = "name",
    ignore_case: bool = True,
    limit: int = Query(default=200, ge=1, le=MAX_LIMIT),
    sort: Sort = "path",
    offset: int = Query(default=0, ge=0, le=PG_BIGINT_MAX),
    filters: Filters = Depends(_filters),
    conn=Depends(get_conn),
):
    result = _run(conn, q, mode, filters, ignore_case, limit, sort, offset)
    return {
        "search": export.query_header(result),
        "hits": [h.__dict__ | {"lines": [ln.__dict__ for ln in h.lines]}
                 for h in result.hits],
    }


@app.get("/export")
def do_export(
    format: Literal["csv", "json"] = "csv",
    q: Text = "",
    mode: Literal["name", "path", "regex", "words"] = "name",
    ignore_case: bool = True,
    limit: int = Query(default=MAX_LIMIT, ge=1, le=MAX_LIMIT),
    sort: Sort = "path",
    offset: int = Query(default=0, ge=0, le=PG_BIGINT_MAX),
    filters: Filters = Depends(_filters),
    conn=Depends(get_conn),
):
    result = _run(conn, q, mode, filters, ignore_case, limit, sort, offset)
    if format == "json":
        body, media = export.to_json(result), "application/json"
    else:
        body, media = export.to_csv(result), "text/csv"
    return PlainTextResponse(
        body, media_type=media,
        headers={"Content-Disposition": f'attachment; filename="filescour-results.{format}"'},
    )
