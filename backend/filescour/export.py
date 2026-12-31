"""Write search results to CSV or JSON.

Both formats record the query and filters that produced the results, so an
exported file says on its own what it is a list of.
"""

from __future__ import annotations

import csv
import io
import json

from .search import Result

CSV_COLUMNS = ["path", "name", "ext", "size", "modified", "source", "cloud", "line", "text"]

# File names and the text of each line come from the indexed files, so anyone who can write a file there can put
# =HYPERLINK(...) in a result. In the CSV, a cell that a spreadsheet could read as a formula gets a ' in front, as
# OWASP's CSV injection page advises: 1 that starts with =, +, -, @, their full-width forms, a tab, a carriage
# return, a line feed. The JSON export keeps every value as it is.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def csv_cell(value):
    return "'" + value if isinstance(value, str) and value.startswith(FORMULA_START) else value


def query_header(result: Result) -> dict:
    header = {
        "mode": result.mode,
        "query": result.query,
        "ignore_case": result.ignore_case,
        "filters": result.filters.as_dict(),
        "total": result.total,
        "returned": len(result.hits),
    }
    # Like the filters, the sort is named only when it is not the default.
    if result.sort != "path":
        header["sort"] = result.sort
    # A page after the 1st names where it starts. The order holds across pages
    # because every sort ends on the path.
    if result.offset:
        header["offset"] = result.offset
    return header


def to_json(result: Result) -> str:
    doc = {
        "search": query_header(result),
        "hits": [
            {
                "path": h.path, "name": h.name, "ext": h.ext, "size": h.size,
                "modified": h.modified, "source": h.source, "cloud": h.cloud,
                "truncated": h.truncated, "archive": h.archive,
                "lines": [{"line": ln.line, "text": ln.text} for ln in h.lines],
            }
            for h in result.hits
        ],
    }
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def to_csv(result: Result) -> str:
    """1 row per matching line, or 1 row per file when there is no line.

    The search itself goes on comment lines that start with '#', ahead of the
    header row.
    """
    out = io.StringIO()
    header = query_header(result)
    out.write(f"# filescour search: {json.dumps(header, sort_keys=True, ensure_ascii=False)}\n")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for h in result.hits:
        base = [csv_cell(v) for v in (h.path, h.name, h.ext, h.size, h.modified, h.source or "", h.cloud)]
        if h.lines:
            for ln in h.lines:
                writer.writerow(base + ["" if ln.line is None else ln.line, csv_cell(ln.text)])
        else:
            writer.writerow(base + ["", ""])
    return out.getvalue()
