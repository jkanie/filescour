#!/usr/bin/env python3
"""Check the README's claim that images and scanned PDFs are found by the words in them.

  readme_ocr_check.py make FOLDER
      Write 3 files into FOLDER: receipt.png (an image of words), scanned.pdf
      (a PDF that holds only a picture of words), notes.txt (plain text).
  readme_ocr_check.py search BASE_URL
      Search the running API by words for the word in each file, and fail
      unless each search finds exactly that file.

make needs Pillow, which the back-end's test extras install.
"""

import json
import sys
import urllib.parse
import urllib.request

FILES = {"receipt.png": "PELICAN HARBOUR 4217", "scanned.pdf": "QUARTZ LANTERN MEADOW", "notes.txt": "copper kettle"}
WORDS = {"receipt.png": "pelican", "scanned.pdf": "lantern", "notes.txt": "kettle"}


def make(folder):
    import os

    from PIL import Image, ImageDraw, ImageFont

    os.makedirs(folder, exist_ok=True)
    font = ImageFont.load_default(size=48)
    for name, text in FILES.items():
        path = os.path.join(folder, name)
        if name.endswith(".txt"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"A plain text file about a {text}.\n")
            continue
        image = Image.new("RGB", (1100, 200), "white")
        ImageDraw.Draw(image).text((40, 60), text, fill="black", font=font)
        image.save(path, "PDF" if name.endswith(".pdf") else "PNG", **({"resolution": 150} if name.endswith(".pdf") else {}))
        print("wrote", path)


def search(base):
    for name, word in WORDS.items():
        query = urllib.parse.urlencode({"q": word, "mode": "words"})
        with urllib.request.urlopen(f"{base.rstrip('/')}/search?{query}", timeout=30) as resp:
            hits = [h["name"] for h in json.loads(resp.read())["hits"]]
        print(f"{word}: {hits}")
        if hits != [name]:
            sys.exit(f'a search by words for "{word}" did not find only {name}')


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "make":
        make(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "search":
        search(sys.argv[2])
    else:
        sys.exit(__doc__)
