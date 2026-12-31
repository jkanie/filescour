"""Read the text inside images with Tesseract OCR.

The tesseract command-line tool reads an image file. For a scanned PDF (1
with no text layer), pdftoppm from poppler-utils first turns each page into
an image, which tesseract then reads. Both run as child processes, each with
a time limit.

When a tool is not on PATH, nothing is read and nothing fails: the file keeps
its name, path, size and date in the index, and its job is skipped with a
reason that starts with SKIPPED. A later scan queues such a file again once
the tools are there (see indexer.py).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import monotonic

import psycopg

LANG_ENV = "FILESCOUR_OCR_LANG"
DEFAULT_LANG = "eng"

# Seconds for 1 image or 1 page, and for all the pages of 1 scanned PDF. The
# PDF limit stays well under the 30 minutes after which a running job is
# taken for dead (see jobs.py). Pages past it are left out, and the text is
# marked as cut.
IMAGE_SECONDS = 120
PDF_SECONDS = 600
# Pages are drawn at 300 dots per inch, in shades of grey, for tesseract.
PDF_DPI = 300

# The start of the error of a job skipped because a tool is missing.
SKIPPED = "not read, no OCR: "

# Each tesseract uses 1 core. Several workers can then run side by side
# without fighting over cores. A value already set in the environment wins.
_THREADS = {"OMP_THREAD_LIMIT": "1"}

# The files whose latest job was skipped because a tool is missing. SKIPPED
# holds no % or _, so it is its own LIKE pattern.
WAITING_SQL = """
SELECT j.file_id FROM jobs j JOIN files f ON f.id = j.file_id
WHERE j.state = 'skipped' AND j.error LIKE %(prefix)s
  AND (%(root)s::integer IS NULL OR f.root_id = %(root)s)
  AND NOT EXISTS (SELECT 1 FROM jobs k WHERE k.file_id = j.file_id AND k.id > j.id)
"""


def waiting(conn: psycopg.Connection, root_id: int | None = None) -> set[int]:
    """The ids of the files left unread because tesseract or pdftoppm is missing."""
    rows = conn.execute(WAITING_SQL, {"prefix": SKIPPED + "%", "root": root_id})
    return {fid for (fid,) in rows}


class ToolMissing(Exception):
    """tesseract, or pdftoppm for a scanned PDF, is not on PATH."""


class OcrError(Exception):
    """A tool ran but could not read the file."""


class TimedOut(OcrError):
    """A tool took longer than its time limit."""


def lang() -> str:
    """The Tesseract language codes, such as eng or eng+deu."""
    return os.environ.get(LANG_ENV, "").strip() or DEFAULT_LANG


def _tools(pdf: bool) -> dict[str, str | None]:
    names = ["tesseract", "pdftoppm"] if pdf else ["tesseract"]
    return {name: shutil.which(name) for name in names}


def missing(pdf: bool = False) -> list[str]:
    """The tools that are not on PATH: tesseract, and pdftoppm for a PDF."""
    return [name for name, exe in _tools(pdf).items() if exe is None]


def _need(pdf: bool) -> dict[str, str]:
    found = _tools(pdf)
    gone = [name for name, exe in found.items() if exe is None]
    if gone:
        raise ToolMissing(" and ".join(gone) + (" is" if len(gone) == 1 else " are")
                          + " not on PATH")
    return found  # type: ignore[return-value]


def _detail(stderr: bytes) -> str:
    lines = [ln.strip() for ln in stderr.decode("utf-8", "replace").splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("Estimating resolution")]
    return " ".join(lines)[:300] or "no reason given"


def _run(args: list[str], seconds: float) -> bytes:
    try:
        done = subprocess.run(args, capture_output=True, timeout=seconds, check=False,
                              env={**_THREADS, **os.environ}, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise TimedOut(f"{Path(args[0]).name} took more than {seconds:g} seconds") from exc
    except OSError as exc:
        raise OcrError(f"{Path(args[0]).name} could not start: {exc}") from exc
    if done.returncode != 0:
        raise OcrError(f"{Path(args[0]).name} failed: {_detail(done.stderr)}")
    return done.stdout


def _text(raw: bytes) -> str:
    # tesseract ends each page with a form feed. Pages go on new lines here,
    # and a regular expression search then sees whole lines.
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    pages = [page.rstrip() for page in text.split("\f")]
    return "\n".join(page for page in pages if page)


def _tesseract(exe: str, image: str, seconds: float) -> str:
    return _text(_run([exe, image, "stdout", "-l", lang()], seconds))


def read_image(path: Path) -> str:
    """The text tesseract finds in 1 image file (every page of a TIFF), or ""."""
    tools = _need(pdf=False)
    return _tesseract(tools["tesseract"], str(path), IMAGE_SECONDS)


def read_pdf(path: Path, pages: int) -> tuple[str, bool]:
    """The text of a PDF with no text layer, page by page.

    Returns the text and whether it was cut short, because the pages took
    longer than PDF_SECONDS in all.
    """
    tools = _need(pdf=True)
    deadline = monotonic() + PDF_SECONDS
    out: list[str] = []
    with tempfile.TemporaryDirectory(prefix="filescour-ocr-") as tmp:
        stem = os.path.join(tmp, "page")
        for n in range(1, pages + 1):
            try:
                _run([tools["pdftoppm"], "-r", str(PDF_DPI), "-gray", "-png", "-f", str(n),
                      "-l", str(n), "-singlefile", str(path), stem], _left(deadline))
                text = _tesseract(tools["tesseract"], stem + ".png", _left(deadline))
            except TimedOut:
                if monotonic() < deadline or not out:
                    raise
                return "\n".join(out), True
            os.unlink(stem + ".png")
            if text:
                out.append(text)
    return "\n".join(out), False


def _left(deadline: float) -> float:
    """Seconds for the next step: up to IMAGE_SECONDS, never past the deadline."""
    left = deadline - monotonic()
    if left <= 0:
        raise TimedOut(f"OCR took more than {PDF_SECONDS} seconds")
    return min(IMAGE_SECONDS, left)
