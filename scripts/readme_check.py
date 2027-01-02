#!/usr/bin/env python3
"""Run the README's own examples in CI, such that a README step that breaks fails the build.

  readme_check.py block HEADING [N]
      Print the Nth fenced code block (1 by default) under the heading
      whose text is HEADING, at any level. The section ends at the next
      heading of the same level or higher. A block inside a list item
      loses the indent of its fence.

  readme_check.py request HEADING BASE_URL
      The section HEADING holds a request block ("METHOD /path" on the
      1st line, then a JSON body) and, after it, a json block with the
      answer. Send the request to BASE_URL and fail unless the answer,
      read as JSON, equals the README's answer.
"""

import json
import re
import sys
import urllib.error
import urllib.request

README = "README.md"


def section(heading):
    lines = open(README, encoding="utf-8").read().split("\n")
    start = level = None
    fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fence = not fence
        if fence:
            continue
        m = re.match(r"^(#{1,6}) (.*)$", line)
        if not m:
            continue
        if start is None and m.group(2).strip() == heading:
            start, level = i + 1, len(m.group(1))
        elif start is not None and len(m.group(1)) <= level:
            return lines[start:i]
    if start is None:
        sys.exit(f'README.md has no heading "{heading}"')
    return lines[start:]


def blocks(heading):
    out, cur = [], None
    indent = ""
    for line in section(heading):
        if line.lstrip().startswith("```"):
            if cur is None:
                cur, indent = [], line[: len(line) - len(line.lstrip())]
            else:
                out.append("\n".join(cur) + "\n")
                cur = None
        elif cur is not None:
            # A block inside a list item is indented: drop the fence's indent.
            cur.append(line[len(indent):] if line.startswith(indent) else line)
    return out


def block(heading, n=1):
    found = blocks(heading)
    if len(found) < n:
        sys.exit(f'"{heading}" has {len(found)} code blocks, not {n}')
    return found[n - 1]


def request(heading, base):
    found = blocks(heading)
    if len(found) < 2:
        sys.exit(f'"{heading}" needs a request block and an answer block')
    first, _, body = found[0].partition("\n")
    method, path = first.split()
    want = json.loads(found[1])
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=body.strip().encode() or None,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            got = json.loads(resp.read())
    except urllib.error.HTTPError as err:
        sys.exit(f"{method} {path} answered {err.code}: {err.read()[:500]!r}")
    if got != want:
        print("README answer:", json.dumps(want, indent=2, sort_keys=True))
        print("Real answer:", json.dumps(got, indent=2, sort_keys=True))
        sys.exit(f'The answer to {method} {path} differs from the one in "{heading}"')
    print(f'{method} {path}: the answer equals the one in "{heading}"')


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) in (2, 3) and args[0] == "block":
        sys.stdout.write(block(args[1], int(args[2]) if len(args) == 3 else 1))
    elif len(args) == 3 and args[0] == "request":
        request(args[1], args[2])
    else:
        sys.exit(__doc__)
