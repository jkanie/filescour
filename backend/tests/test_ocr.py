"""Text read from images and scanned PDFs with Tesseract OCR.

The images and PDFs are drawn with Pillow in each test, and the real tesseract
and pdftoppm read them. The tests for a missing tool point PATH at a folder
that holds only the tools the test allows.
"""

from __future__ import annotations

import os
import shutil

import pytest
from fastapi.testclient import TestClient

from filescour import extract, indexer, jobs, ocr
from filescour.api import app
from filescour.search import Filters, search

from .helpers import (
    image_bytes,
    multipage_tiff,
    pdf_with_text,
    scanned_pdf,
    write,
    zip_bytes,
)

RECEIPT = ["Invoice 4417 paid in full", "Receipt from Harbour Books"]

FORMATS = [("png", "PNG"), ("jpg", "JPEG"), ("jpeg", "JPEG"), ("tif", "TIFF"),
           ("tiff", "TIFF"), ("bmp", "BMP"), ("gif", "GIF"), ("webp", "WEBP")]


def build(conn, root, files):
    for rel, data in files.items():
        write(root / rel, data)
    rid = indexer.add_root(conn, str(root))
    scanned = indexer.scan_root(conn, rid)
    jobs.run(conn)
    return rid, scanned


def names(result):
    return [h.name for h in result.hits]


@pytest.fixture
def only(tmp_path_factory, monkeypatch):
    """only("tesseract") leaves only tesseract on PATH, only() leaves no tool."""
    real = {tool: shutil.which(tool) for tool in ("tesseract", "pdftoppm")}

    def keep(*tools):
        folder = tmp_path_factory.mktemp("bin")
        for tool in tools:
            os.symlink(real[tool], folder / tool)
        monkeypatch.setenv("PATH", str(folder))
    return keep


@pytest.mark.parametrize("ext, fmt", FORMATS)
def test_every_image_type_is_read(tmp_path, ext, fmt):
    p = write(tmp_path / f"receipt.{ext}", image_bytes(RECEIPT, fmt))
    got = extract.extract(p, ext)
    assert (got.source, got.truncated) == ("ocr", False)
    assert got.text.split("\n") == ["Invoice 4417 paid in full", "", "Receipt from Harbour Books"]


def test_every_page_of_a_tiff_is_read(tmp_path):
    p = write(tmp_path / "pages.tif", multipage_tiff([["Page one says alpha"], ["Page two says omega"]]))
    assert extract.extract(p, "tif").text == "Page one says alpha\nPage two says omega"


def test_a_scanned_pdf_is_read_page_by_page(tmp_path):
    p = write(tmp_path / "scan.pdf", scanned_pdf([RECEIPT, ["Second page total 88"]]))
    got = extract.extract(p, "pdf")
    assert got.source == "ocr"
    assert got.text.split("\n") == [
        "Invoice 4417 paid in full", "", "Receipt from Harbour Books", "Second page total 88"]


def test_a_pdf_with_a_text_layer_is_not_read_with_ocr(tmp_path, only):
    p = write(tmp_path / "letter.pdf", pdf_with_text("Invoice 4417 paid"))
    only()  # no tool at all, and the text layer is still read
    got = extract.extract(p, "pdf")
    assert (got.text.strip(), got.source) == ("Invoice 4417 paid", "pdf")


def test_text_from_images_is_found_by_every_text_search_and_the_source_filter(conn, tmp_path):
    build(conn, tmp_path, {
        "receipts/may.png": image_bytes(RECEIPT, "PNG"),
        "receipts/june.jpg": image_bytes(["Invoice 5120 due"], "JPEG"),
        "scans/old.pdf": scanned_pdf([["Lease signed 1998"], ["Invoice 4417 copy"]]),
        "letters/real.pdf": pdf_with_text("Invoice 4417 paid"),
        "notes/a.txt": "Invoice 4417 noted\n",
    })
    assert jobs.summary(conn) == {"queued": 0, "running": 0, "done": 5, "failed": 0, "skipped": 0}
    (hit,) = search(conn, "harbour", "regex").hits
    assert (hit.name, hit.source) == ("may.png", "ocr")
    assert [(ln.line, ln.text) for ln in hit.lines] == [(3, "Receipt from Harbour Books")]
    assert names(search(conn, "4417", "regex")) == ["real.pdf", "a.txt", "may.png", "old.pdf"]
    assert names(search(conn, r"^Invoice [0-9]+ (paid|due)", "regex", Filters(source="ocr"))) == [
        "june.jpg", "may.png"]
    (hit,) = search(conn, "lease 1998", "words").hits
    assert (hit.name, hit.source, hit.lines[0].text) == ("old.pdf", "ocr", "Lease signed 1998 Invoice 4417 copy")
    assert names(search(conn, "invoice 4417", "words", Filters(source="ocr"))) == ["may.png", "old.pdf"]
    assert names(search(conn, "invoice 4417", "words", Filters(source="pdf"))) == ["real.pdf"]
    assert names(search(conn, "", "name", Filters(source="ocr", exts=("pdf",)))) == ["old.pdf"]
    assert search(conn, "", "name", Filters(source="none")).hits == []
    with TestClient(app, base_url="http://localhost") as c:
        body = c.get("/search", params={"q": "4417", "mode": "words", "source": "ocr"}).json()
        assert [h["name"] for h in body["hits"]] == ["may.png", "old.pdf"]
        assert body["search"]["filters"] == {"source": "ocr"}
        exp = c.get("/export", params={"format": "csv", "q": "harbour", "mode": "regex", "source": "ocr"})
        assert exp.text.splitlines()[2].endswith(",ocr,local,3,Receipt from Harbour Books")


def test_an_image_with_no_text_is_read_and_keeps_no_text(conn, tmp_path):
    from PIL import Image

    blank = tmp_path / "sky.png"
    Image.new("L", (800, 600), 255).save(blank)
    build(conn, tmp_path, {})
    assert jobs.summary(conn)["done"] == 1
    (hit,) = search(conn, "", "name", Filters(source="none")).hits
    assert (hit.name, hit.source, hit.truncated) == ("sky.png", None, False)


def test_an_image_tesseract_cannot_read_fails_with_the_reason(conn, tmp_path):
    build(conn, tmp_path, {"broken.png": b"\x89PNG\r\n\x1a\n not really"})
    (failed,) = jobs.failed(conn)
    assert failed["error"].startswith("OCR failed: tesseract failed: ")
    assert names(search(conn, "broken", "name")) == ["broken.png"]


def test_the_language_comes_from_the_environment(conn, tmp_path, monkeypatch):
    monkeypatch.setenv(ocr.LANG_ENV, " ")
    assert ocr.lang() == "eng"
    monkeypatch.setenv(ocr.LANG_ENV, "eng")
    p = write(tmp_path / "a.png", image_bytes(["Language check 3301"], "PNG"))
    assert extract.extract(p, "png").text == "Language check 3301"
    monkeypatch.setenv(ocr.LANG_ENV, "xxx")
    build(conn, tmp_path, {})
    (failed,) = jobs.failed(conn)
    assert "Failed loading language 'xxx'" in failed["error"]


def test_without_tesseract_images_keep_name_path_size_date_and_nothing_fails(conn, tmp_path, only, capsys):
    from filescour.__main__ import main

    files = {
        "may.png": image_bytes(RECEIPT, "PNG"),
        "old.pdf": scanned_pdf([["Lease signed 1998"]]),
        "real.pdf": pdf_with_text("Invoice 4417 paid"),
        "a.txt": "Invoice 4417 noted\n",
    }
    for rel, data in files.items():
        write(tmp_path / rel, data)
    only()
    rid = indexer.add_root(conn, str(tmp_path))
    assert indexer.scan_root(conn, rid).queued == 4
    assert main(["work"]) == 0
    assert capsys.readouterr().out == (
        "4 jobs run, 2 done, 0 failed, 2 skipped in total\n"
        "2 images and scanned PDFs not read: tesseract or pdftoppm is not on PATH\n")
    errors = dict(conn.execute(
        "SELECT f.name, j.error FROM jobs j JOIN files f ON f.id = j.file_id WHERE j.state = 'skipped'"))
    assert errors == {
        "may.png": "not read, no OCR: tesseract is not on PATH",
        "old.pdf": "not read, no OCR: PDF has no text layer, and tesseract and pdftoppm are not on PATH",
    }
    assert jobs.no_ocr(conn) == 2
    assert jobs.no_ocr(conn, rid) == 2
    assert names(search(conn, "", "name", Filters(source="none"))) == ["may.png", "old.pdf"]
    assert names(search(conn, "may", "name")) == ["may.png"]
    assert names(search(conn, "4417", "regex")) == ["a.txt", "real.pdf"]
    with TestClient(app, base_url="http://localhost") as c:
        assert c.get("/jobs").json() == {"queued": 0, "running": 0, "done": 2, "failed": 0,
                                         "skipped": 2, "no_ocr": 2}
        assert c.get("/jobs", params={"root": rid}).json()["no_ocr"] == 2
        assert c.post("/jobs/run").json()["no_ocr"] == 2

    # Re-scans queue nothing while the tool is missing.
    again = indexer.scan_root(conn, rid)
    assert (again.unchanged, again.queued) == (4, 0)

    # tesseract alone reads the image. The scanned PDF still needs pdftoppm.
    only("tesseract")
    assert indexer.scan_root(conn, rid).queued == 1
    jobs.run(conn)
    assert names(search(conn, "harbour", "regex", Filters(source="ocr"))) == ["may.png"]
    assert jobs.no_ocr(conn) == 1
    assert indexer.scan_root(conn, rid).queued == 0

    # With both tools, the next scan queues the PDF, and later scans queue nothing.
    only("tesseract", "pdftoppm")
    assert indexer.scan_root(conn, rid).queued == 1
    jobs.run(conn)
    assert names(search(conn, "lease 1998", "words", Filters(source="ocr"))) == ["old.pdf"]
    assert jobs.no_ocr(conn) == 0
    # The skipped jobs made way for the jobs that read the files.
    assert jobs.summary(conn) == {"queued": 0, "running": 0, "done": 4, "failed": 0, "skipped": 0}
    assert indexer.scan_root(conn, rid).queued == 0


def test_only_pdftoppm_missing_skips_scanned_pdfs_alone(conn, tmp_path, only):
    files = {"may.png": image_bytes(RECEIPT, "PNG"), "old.pdf": scanned_pdf([["Lease signed 1998"]])}
    for rel, data in files.items():
        write(tmp_path / rel, data)
    only("tesseract")
    build(conn, tmp_path, {})
    (error,) = conn.execute("SELECT error FROM jobs WHERE state = 'skipped'").fetchone()
    assert error == "not read, no OCR: PDF has no text layer, and pdftoppm is not on PATH"
    assert names(search(conn, "4417", "words", Filters(source="ocr"))) == ["may.png"]


def test_a_changed_image_is_read_again(conn, tmp_path):
    p = write(tmp_path / "note.png", image_bytes(["Old words here"], "PNG"), mtime_ns=1_700_000_000_000_000_000)
    rid, _ = build(conn, tmp_path, {})
    assert indexer.scan_root(conn, rid).queued == 0
    write(p, image_bytes(["New words here"], "PNG"), mtime_ns=1_700_000_100_000_000_000)
    assert indexer.scan_root(conn, rid).queued == 1
    jobs.run(conn)
    assert names(search(conn, "new words", "words")) == ["note.png"]
    assert search(conn, "old", "regex").hits == []


def test_a_slow_scanned_pdf_keeps_the_pages_read_in_time_and_is_marked_cut(conn, tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ocr, "monotonic", lambda: clock[0])
    real = ocr._tesseract

    def slow(*args):
        text = real(*args)
        clock[0] += ocr.PDF_SECONDS  # the 1st page uses up all the time
        return text

    monkeypatch.setattr(ocr, "_tesseract", slow)
    build(conn, tmp_path, {"long.pdf": scanned_pdf([["First page 7001"], ["Second page 7002"]])})
    (hit,) = search(conn, "page", "regex").hits
    assert (hit.source, hit.truncated, [ln.text for ln in hit.lines]) == ("ocr", True, ["First page 7001"])


def test_time_limits(tmp_path, monkeypatch):
    p = write(tmp_path / "scan.pdf", scanned_pdf([["Too slow"]]))
    monkeypatch.setattr(ocr, "PDF_SECONDS", 0)
    with pytest.raises(extract.ExtractError, match="OCR failed: OCR took more than 0 seconds"):
        extract.extract(p, "pdf")
    monkeypatch.setattr(ocr, "IMAGE_SECONDS", 0.001)
    img = write(tmp_path / "a.png", image_bytes(["Too slow"], "PNG"))
    with pytest.raises(extract.ExtractError, match="tesseract took more than 0.001 seconds"):
        extract.extract(img, "png")


def test_images_inside_a_zip_are_listed_not_read(conn, tmp_path):
    build(conn, tmp_path, {"photos.zip": zip_bytes([
        ("may.png", image_bytes(RECEIPT, "PNG")),
        ("old.pdf", scanned_pdf([["Lease signed 1998"]])),
        ("note.txt", "Invoice 4417 noted\n"),
    ])})
    assert names(search(conn, "", "name", Filters(source="none"))) == ["photos.zip", "may.png", "old.pdf"]
    assert names(search(conn, "4417", "regex")) == ["note.txt"]
    assert not extract.wants_entry_content("png")
    assert extract.wants_content("png") and extract.wants_entry_content("pdf")


def test_a_database_from_before_ocr_gets_the_wider_check(conn):
    from filescour import db

    conn.execute("ALTER TABLE files DROP CONSTRAINT files_content_source_check")
    conn.execute("ALTER TABLE files ADD CONSTRAINT files_content_source_check "
                 "CHECK (content_source IN ('file', 'pdf', 'doc'))")
    db.init_schema(conn)
    (check,) = conn.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'files_content_source_check'"
    ).fetchone()
    assert "'ocr'" in check

