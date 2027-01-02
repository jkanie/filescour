# filescour

[![CI](https://github.com/jkanie/filescour/actions/workflows/ci.yml/badge.svg)](https://github.com/jkanie/filescour/actions/workflows/ci.yml)

A web app that indexes the folders you choose and searches them by file name, by full path, by the text inside the files (regular expressions or words). Every search takes the same filters, and the results export to CSV or JSON.

![A words search for "invoice": a Markdown note, a PNG receipt, a scanned PDF, the last 2 read by OCR](docs/images/search-ocr.png)

The search screen on a made-up folder. The "Text from" column says `ocr` for the text that Tesseract read from the image and from the scanned PDF.

An example: search the text for `4417` and get every file, in all the folders you added, whose text holds `4417`, each with its matching lines. For OneDrive or Dropbox folders, it never down-loads a file behind your back. On request, it down-loads online-only files, reads them, then puts each one back online only.

## What it does

- Indexes 1 or more folders, recursively. It skips every name that starts with a dot (such as `.git`) and never follows a symbolic link. A link loop therefore cannot trap a scan.
- Leaves out a file or folder whose name is not valid Unicode, such as `caf\xe9.txt` from an old Latin-1 disk on Linux, with all that is below it, because PostgreSQL text cannot hold such a name. The scan goes on with the other files and counts what it left out: `2 left out (name not valid Unicode)` after the CLI's `scan` line, `bad_names` in the API's scan answer.
- Records each file's name, path, type, size, modified time, cloud state at once, all from the folder listing, with no file opened. Text extraction is slower, and it runs afterwards from a job queue.
- Never opens a file whose data is online only, such as a OneDrive or Dropbox file that is not on this device. Opening one would make the cloud service down-load it. See [Online-only files](#online-only-files).
- Reads online-only files on request: it down-loads each one, reads its text, then sets it back to online only, or keeps it on this device if you ask. A journal row records each file's earlier state before anything changes it, so after a crash or a restart, the next run still puts every file back. See [Reading online-only files](#reading-online-only-files). Windows only.
- Reads the text of plain-text files (UTF-8, with or without a byte order mark, or UTF-16 with one), the text layer of PDFs, the paragraphs of Word (`.docx`) and OpenDocument (`.odt`) files. Other files stay searchable by name, path, size, date.
- Reads the text inside images (`.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.bmp`, `.gif`, `.webp`) and scanned PDFs with Tesseract OCR (optical character recognition). See [Text in images](#text-in-images).
- Indexes the entries of `.zip` files as rows of their own, with paths such as `backup.zip!/notes/may.txt`, and reads their text the same way. See [Zip files](#zip-files).
- Re-scans quickly. A file whose size and modified time have not changed keeps its row and its text, and no job is queued for it. The 1 exception is an image or a scanned PDF left unread because an OCR tool was missing: the 1st scan that finds the tool queues it.
- Searches in 4 modes:
  - File name: a plain substring, where `%` and `_` are ordinary characters.
  - Full path: the same, over the whole path.
  - Text, by regular expression: PostgreSQL's own engine, line by line, like `grep`. Each hit lists up to 5 matching lines from the top of the file, with their line numbers.
  - Text, by words: PostgreSQL full-text search, with a short snippet per hit.
  - In every mode, `café` typed with `é` as 1 code point also finds a name or a text that writes it as `e` plus U+0301, the combining acute accent, as files made on a Mac often do, and the other way round. Text is stored in that 1-code-point form (NFC), so a file read before this rule keeps its old form until it changes.
- Filters by folder (sub-folders included), file type, size range, modified date range, where the text came from (a text file, a PDF, a Word or OpenDocument file, OCR of an image or a scanned PDF, no text at all), where the data is (on this disk, online only, not known). Every filter is 1 condition in the query, which lets them combine freely.
- Exports the results to CSV or JSON. Both files record the query and filters that produced them. In the CSV, a name or a line of text that starts with `=`, `+`, `-`, `@`, their full-width forms, a tab, a carriage return, a line feed gets a `'` in front, as OWASP's CSV injection page advises, such that a spreadsheet does not run a formula that a file holds. The JSON keeps every value as it is.
- Runs the job queue on PostgreSQL. Workers claim jobs with `FOR UPDATE SKIP LOCKED`. Several can therefore run at once, and no 2 ever take the same job.
- Puts a job back in the queue when its worker died: each run of the queue (`work`, `POST /jobs/run`) 1st re-queues every job that has been `running` for more than 30 minutes, with the reason in its error column. A job claimed 3 times fails for good, with "gave up after 3 attempts" as its reason. `work` prints both counts when either is above 0, and `POST /jobs/run` answers with `requeued` and `gave_up` beside `processed`.

## Who it is for

Anyone with a lot of files on their own drives who needs to find a document by what it says, not only by what it is called. A typical case is an old letter, receipt, note somewhere among thousands of folders.

## Built with

- Back-end: Python and FastAPI. Built and tested with Python 3.13.18, FastAPI 0.170.8, psycopg 3.2.9, pypdf 7.4.2. Zip files are read with `zipfile` from Python's standard library. The package needs Python 3.11 or later.
- OCR: the `tesseract` command from Tesseract, and the `pdftoppm` command from Poppler for scanned PDFs, each run as a separate program. Built and tested with Tesseract 5.3.4 and Poppler 24.02.0.
- Database: PostgreSQL with the `pg_trgm` extension. Built and tested with PostgreSQL 16.15. The schema uses generated columns, which need PostgreSQL 12 or later.
- Front-end: Next.js 16.4.6 with React 19.2.9 and TypeScript 5.9.3, built and tested with Node.js 22.23.4.
- Tests: pytest 9.0.3 with Hypothesis 6.135.0 and Pillow 13.0.0 (which draws the test images) for the back-end, and Vitest 4.1.12 for the front-end.

## Set-up

You need a PostgreSQL server that you can create databases on, Python 3.11 or later, Node.js 22, Tesseract with Poppler's `pdftoppm` for the text in images.

On WSL or Ubuntu, install Tesseract and Poppler:

```sh
sudo apt update
sudo apt install tesseract-ocr poppler-utils
```

Without them, filescour still runs, and images and scanned PDFs are found by name, path, size, date only (see [When a tool is missing](#when-a-tool-is-missing)).

Create the database:

```sh
createdb filescour
```

Start the API:

```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[test]"
export FILESCOUR_DATABASE_URL=postgresql://localhost/filescour
uvicorn filescour.api:app --port 8000
```

Start the search screen in a 2nd terminal, then open http://localhost:3000:

```sh
cd frontend
npm ci
npm run dev
```

The screen calls the API at `http://localhost:8000`. Set `NEXT_PUBLIC_FILESCOUR_API` to use another address, and set `FILESCOUR_CORS_ORIGINS` on the API (a comma-separated list) when the screen runs anywhere other than `http://localhost:3000`. The API answers only requests whose `Host` is `localhost`, `127.0.0.1` or `[::1]`, any port, and refuses others with 400. A web page that points its own name at 127.0.0.1 (DNS rebinding) could otherwise read the search results, with the lines of your files, as same-origin. Set `FILESCOUR_ALLOWED_HOSTS` (a comma-separated list) to reach the API under another name.

### From the command line

The same steps work without the screen:

```sh
python -m filescour add ~/Documents   # prints the folder id
python -m filescour add /mnt/c/Users/me/Notes --extract-unknown
python -m filescour scan              # scans every folder
python -m filescour work              # extracts the queued text
python -m filescour roots             # lists the folders
python -m filescour fetch PATH...     # queues online-only files to read, then put back
python -m filescour fetch --keep PATH # queues them to read and keep on this device
python -m filescour fetch-run         # runs the queue (Windows only)
python -m filescour fetch-run --max-file-mb 50 --free-floor-mb 4096
```

## Tests

The back-end tests run against a real PostgreSQL, in a database that they wipe. They also need `tesseract` and `pdftoppm` on PATH (see [Set-up](#set-up)), and they stop with that reason when either is missing:

```sh
createdb filescour_test
cd backend
. .venv/bin/activate
export FILESCOUR_TEST_DATABASE_URL=postgresql://localhost/filescour_test
pytest
```

The main test checks every search against a plain scan of the same files. It builds a seeded random tree of 70 files, then Hypothesis draws up to 300 cases (a mode, a query, any mix of filters), and each search must return exactly the files and lines that a slow, obvious Python scan returns. Other tests cover the exact bounds of every filter, the export bytes, re-scans after changes, 4 workers draining 300 jobs at once. The online-only tests stand in for the Windows attributes, since Linux has none: they set each file's attributes, then check that no online-only file is ever opened, that a file is read once it comes down to the disk, that a worker checks again just before it opens a file. The down-load tests stand in for Windows and the sync app in the same way, and they check that the earlier state is saved before the first change, that a crash half-way is undone by the next run, that a file not yet back online keeps its journal row open, the size cap, the free-space floor. The zip tests build small zips on the fly. They check the entry paths and text, every search mode, both exports, re-scans of a changed zip and of a deleted one, that an online-only zip is never opened, each guard in [Zip files](#zip-files). The OCR tests draw images in all 8 types, a 2-page TIFF, scanned PDFs with Pillow, then run the real `tesseract` and `pdftoppm` on them. They check the text in regular expression and word searches, the `ocr` source filter, a PDF with a text layer read without OCR, the time limits, the language setting. They also take each tool off PATH in turn, then check that nothing fails, that a re-scan queues nothing, that the 1st scan with the tool back reads the files.

The front-end tests cover the form-to-query rules, the text extraction line, how a zip entry is told apart from a file on the disk:

```sh
cd frontend
npm test
npm run typecheck
npm run build
```

On every push and pull request, GitHub Actions runs the back-end tests (`pytest` against a PostgreSQL 16 service, with `tesseract-ocr` and `poppler-utils` from apt) with Python 3.11 and 3.13. It also runs the front-end checks (`npm test`, `npm run typecheck`, `npm run build`) with Node.js 22 and 24 (see [.github/workflows/ci.yml](.github/workflows/ci.yml)). A 3rd job follows [Set-up](#set-up) as written, up to the API (the apt lines, `createdb`, the back-end steps), on a PostgreSQL 16 service. It adds a folder with an image, a scanned PDF and a text file, runs `scan` and `work`, then fails unless a search by words finds each file by the words in it. `scripts/readme_check.py` reads the steps from this file, such that a README step that stops working fails CI.

Besides pushes and pull requests, GitHub Actions runs the CI work-flow every Monday at 09:23 UTC. A break that comes from a new release of a tool, a package, the runner image then shows within a week, with no push needed.

## How search decides

- Name and path searches ignore case unless "Ignore case" is off. They match a plain substring, with no wildcards.
- A regular expression matches line by line. A file is a hit when at least 1 of its lines matches, and `^`, `$`, `\A`, `\Z` match at the start and end of each line. The syntax is PostgreSQL's ([POSIX regular expressions](https://www.postgresql.org/docs/current/functions-matching.html#FUNCTIONS-POSIX-REGEXP)).
- Word search uses PostgreSQL's `simple` text search configuration, with no stemming. It covers characters 1 to 500,000 of each file, which keeps every index entry under PostgreSQL's 1 MB limit. Name, path, regular-expression searches cover all of the stored text.
- Text is stored up to 10,000,000 characters per file, and per zip entry. A longer file is cut there and marked as cut in the results.
- The date filters work in UTC. The API's `modified_after` includes its moment and `modified_before` excludes its moment. On the screen, "Modified to" includes the whole day you pick.
- Results come in path order unless the Sort list on the screen (or the API's `sort`) asks for another order: name, size, modified date, each either way. The screen shows 200 results a page, with the total count of matches, plus Previous page and Next page buttons that keep the search on the screen. Export CSV and Export JSON keep the sort and always start at the 1st match (up to 1,000 rows).

## Word and OpenDocument files

A `.docx` or `.odt` file is a zip of XML parts. A worker reads the paragraphs from those parts with the Python standard library, 1 line per paragraph, such that a regular expression search can show the matching lines. In a `.docx`, the body comes first, then the headers, footers, footnotes, endnotes. In an `.odt`, headings, list items, notes count as paragraphs, and runs of spaces, tabs, line breaks keep their place. The source filter calls this text `doc`.

| Case | What happens |
| --- | --- |
| An XML part over 64 MB uncompressed | The document gets no text. The size is checked before the part is read, and a part that holds more than it declares is cut off at the limit and refused. |
| A part with a DOCTYPE | Refused before it is parsed. Word and OpenDocument never write one, and it is the only place XML entities can be declared, so entity expansion cannot run. |
| A broken zip, damaged compressed data, a missing main part, XML that is not well-formed, a document with no text | The document keeps its name, path, size, date in the index without text. |

In each of these cases a document on the disk has its job marked failed, with the reason. A document inside a zip keeps its entry row without text, the same as a broken PDF entry.

A database made before this release gets the wider `content_source` check the next time the schema set-up runs.

## Text in images

A worker reads the text inside an image with the `tesseract` command of [Tesseract](https://github.com/tesseract-ocr/tesseract). It runs as a separate program with a time limit, and it needs no Python package. The source filter calls this text `ocr`.

- Images: `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.bmp`, `.gif`, `.webp`. Every page of a multi-page TIFF is read. An animated GIF gives the text of its 1st frame.
- Scanned PDFs: a PDF with no text on any page. The `pdftoppm` command of [Poppler](https://poppler.freedesktop.org/) draws each page at 300 dots per inch, then `tesseract` reads it. A PDF with a text layer is read from that layer, with no OCR, as before.
- Each line that Tesseract reads is 1 line of the text. A regular expression search therefore shows the matching lines, as for a text file.
- An image in which Tesseract finds no text, such as most photos, counts as read. Its job is done, and it is found by name, path, size, date, like any file with no text.
- Language: `FILESCOUR_OCR_LANG` takes Tesseract's language codes, such as `deu` or `eng+fra`. The default is `eng`. Each language needs its data package, such as `sudo apt install tesseract-ocr-deu`, and `tesseract --list-langs` lists the installed ones. A code with no data makes each job fail with Tesseract's reason.
- Time limits: 120 seconds for 1 image or 1 page, 600 seconds for all the pages of 1 PDF. A PDF that takes longer keeps the text of the pages read in time, and it is marked as cut. Each `tesseract` uses 1 processor core (`OMP_THREAD_LIMIT=1`, unless the environment sets another value). Several workers can then run side by side.
- A database made before this release gets the wider `content_source` check the next time the schema set-up runs.

Speed, measured on 1 run of `python -m filescour work` here: 6 image files (5 PNG, 1 JPEG) and a 10-page scanned PDF, all A4 pages of printed text at 300 dots per inch, 631 words a page. The 16 pages took 44 seconds with 1 worker, on 2 cores of an Intel Xeon at 2.1 GHz that ran other work at the same time. That is about 2 seconds per image and 3 seconds per PDF page, of which drawing the page takes about 0.5 seconds. Tesseract found all 165 copies of `4417` in them, 67 in the images and 98 in the PDF. At that rate, 1,000 scanned pages take about 50 minutes.

### When a tool is missing

| Case | What happens |
| --- | --- |
| `tesseract` is not on PATH | Images and scanned PDFs keep their names, paths, sizes, dates in the index, with no text. Their jobs are skipped, not failed, with the reason, such as "not read, no OCR: tesseract is not on PATH". A re-scan queues nothing new for them. |
| `pdftoppm` is not on PATH | Images are read. Scanned PDFs are skipped in the same way. |
| The tool is installed later | The 1st scan that finds it queues those files again, and the worker reads them. |

`GET /jobs` and `POST /jobs/run` count these files in `no_ocr`. `work` prints the count, and the screen shows it on its text extraction line.

## Zip files

A `.zip` file goes on the job queue like a text file. A worker opens it and adds a row for each entry, with the entry's name, type, uncompressed size, date. Text files, PDFs, Word files, OpenDocument files inside the zip get their text, read the same way as files on the disk. OCR is the exception: images inside a zip are listed, not read, and a PDF inside a zip is read from its text layer only.

- An entry's path is the zip's path, then `!/`, then its path inside the zip: `/home/user/old/backup.zip!/notes/may.txt`.
- Search by name, by path, by text finds entries the same way as files, and every filter applies to them. A folder filter on the zip's folder includes its entries.
- The API and the JSON export name the zip that holds each entry in the field `archive` (`null` for a file on the disk). The CSV export lists entries in the same columns as files.
- Folders inside a zip get no row of their own. Names that start with a dot are skipped, the same as in a scan.
- The zip itself counts as a cloud file. An online-only zip is never opened, and the worker checks again just before it opens one. Its entries take the zip's cloud state. A request to read online-only files leaves zip files out (they count as files with no text), and it never down-loads a zip entry on its own.
- A re-scan keeps the entries of an unchanged zip. A changed zip loses its old entries at that scan and goes on the queue again. A deleted zip takes its entries with it.
- When 2 entries have the same name, the 1st one keeps the row. A real file at the same path as an entry (inside a folder named `backup.zip!`) wins over the entry.
- When the date in the zip is not a valid date, the entry takes the zip file's own modified time.

The guards against hostile zips, such as zip bombs:

| Case | What happens |
|---|---|
| More than 10,000 entries | The zip is not expanded, and its job fails with the reason. |
| Text files, PDFs, Word files, OpenDocument files inside it add up to more than 256 MB uncompressed | The zip is not expanded, and its job fails with the reason. The sizes are checked before any entry is read. Other entries, such as photos, are never read, and their sizes do not count. |
| An encrypted entry | It gets a row with its name, size, date, but its data is never read. |
| An entry that holds more data than its header says | It gets a row, but no text. |
| A name that could point outside the zip: an absolute path, a drive letter such as `C:`, a `..` or `.` part, an empty part, a backslash | It gets no row. |
| A zip inside the zip | It gets a row, but its own entries are not indexed. |
| A file that is not a readable zip | Its job fails with "not a readable zip". The file is still found by name and path. |

## Online-only files

OneDrive, Dropbox and other services that use the Windows Cloud Files API keep a placeholder on disk for a file whose data is online. Opening or reading the placeholder makes the service down-load the file. filescour therefore reads each file's attributes from the folder listing (Python's `os.scandir`, which on Windows needs no extra system call per file and opens no file) and gives each file 1 of 3 states:

| State | When | Text read? |
|---|---|---|
| `local` | No recall or offline attribute is set. | Yes. |
| `online` | `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`, `FILE_ATTRIBUTE_RECALL_ON_OPEN` or `FILE_ATTRIBUTE_OFFLINE` is set. | Never. |
| `unknown` | The attributes cannot be read: filescour runs on Linux inside WSL, and the folder is on a Windows drive (a `drvfs` mount such as `/mnt/c`). | Only for a folder added with `--extract-unknown` (or `"extract_unknown": true`). |

The attribute values come from Microsoft's [File Attribute Constants](https://learn.microsoft.com/en-us/windows/win32/fileio/file-attribute-constants) page. An online file keeps its name, path, size, date in the index, so it is still found by name and path. A file that comes down to the disk is read at the next scan. A file that goes online after it was read keeps its text. Just before a worker opens a file, it reads the attributes again (on Windows with `FindFirstFileW`, which lists the file without opening it), and a file that went online since the scan is skipped, not read.

## Reading online-only files

On request, filescour reads files whose data is online only, in 1 of 2 modes:

| Mode | What happens | Afterwards |
|---|---|---|
| `temporary` (the default) | The file comes down, its text goes into the index, then the file is set back to online only. | The text is searchable, and the disk space is given back. |
| `keep` | The file comes down and its text goes into the index. | The file stays "always available" on this device. |

How a run works:

- A request only adds rows to a journal (the `fetches` table). A run does the work, at once or later ("Queue for later" on the screen).
- Before the first change to a file, its row records the file's attributes, and that write is committed.
- The changes use the commands that Microsoft documents for OneDrive [Files On-Demand states](https://learn.microsoft.com/en-us/onedrive/files-on-demand-windows): `attrib +p` (always available, which down-loads the file), then `attrib -p` and `attrib +u` (online only, which frees the space).
- A row in mode `temporary` closes only once the file reads as online only again. A run starts with any rows left open, which puts files back before new ones come down.
- A run has 3 limits, each one configurable:

  | Limit | Default | Environment setting | Per run |
  |---|---|---|---|
  | Space to leave free on the drive. A run stops before a down-load would go under it. | 2048 MB | `FILESCOUR_FETCH_FREE_FLOOR_MB` | `free_floor_mb`, `--free-floor-mb` |
  | Largest file to down-load. A larger file is skipped. | 500 MB | `FILESCOUR_FETCH_MAX_FILE_MB` | `max_file_mb`, `--max-file-mb` |
  | Wait for 1 file to come down or go back. | 120 seconds | `FILESCOUR_FETCH_WAIT_SECONDS` | `wait_seconds`, `--wait-seconds` |

  A value set for 1 run (an API parameter, a command-line option, a field on the screen) wins over the environment, and the environment wins over the default. Each value is a whole number, 0 or more.
- 1 run at a time: a 2nd run that starts while 1 is going stops at once. 2 runs could otherwise set a file back to online only while the other is still reading it.

## API

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | Reports the version. |
| GET | `/roots` | Lists the folders, with counts of files, online-only files, files whose cloud state is not known, zip entries. `bytes` is the size of the files on the disk, a zip at its own size, its entries not counted again. |
| GET | `/roots/{id}` | 1 folder with the same counts. An id with no folder gives 404. |
| GET | `/roots/{id}/extensions` | The file endings of 1 folder, each with its count of files and their total bytes, the most files 1st, then A to Z. Zip entries count, as `/search` finds them too. A file with no ending has `""`. Each `ext` works as is in the `ext` filter of `/search`. An id with no folder gives 404. |
| GET | `/roots/{id}/largest?limit=10&ext=mp4&min_size=0` | The biggest files of 1 folder, such as to free space: `path`, `size`, `mtime`, `cloud`, the most bytes 1st, then by path. A zip counts as 1 file at its own size, and its entries are not listed. `limit` is 1 to 1000 (10 by default). `ext` keeps only those endings, as for `/search` (repeatable or comma-separated, dots and case do not matter), such as the biggest videos only. `min_size` keeps only files of at least that many bytes (0 by default). An id with no folder gives 404. |
| GET | `/roots/{id}/newest?limit=10&ext=docx` | The files of 1 folder changed last, such as to find what was just saved: the rows, `limit`, `ext`, `min_size` of `/largest`, the newest `mtime` 1st, then by path, such as the newest files of 100 MB or more. |
| POST | `/roots` | Adds a folder. Body: `{"path": "/home/jon/Documents", "extract_unknown": false}`. Answers 201 with `{"id": 1, "created": true}`. A folder already in the index keeps its id, takes the new `extract_unknown`, answers 200 with `"created": false`. |
| DELETE | `/roots/{id}` | Removes a folder and its rows from the index. The files on disk are not touched. An id with no folder gives 404. |
| POST | `/roots/{id}/scan` | Scans a folder and queues text extraction. |
| GET | `/jobs` | Counts jobs by state: queued, running, done, failed, skipped. `no_ocr` counts the images and scanned PDFs left unread because `tesseract` or `pdftoppm` is not on PATH (their jobs count as skipped). `?root=ID` counts only the jobs of that folder's files. An id with no folder gives 404. |
| GET | `/jobs/failed?limit=N` | Lists up to N failed jobs (100 by default, at most 1000), the most recent 1st, each with its file's path, the reason, the attempts. `?root=ID` lists only the failed jobs of that folder's files. An id with no folder gives 404. |
| POST | `/jobs/failed/retry` | Puts every failed job back in the queue, with its attempts at 0 and its reason cleared, such as after the files are fixed. Returns the count as `requeued`. `?root=ID` queues again only the failed jobs of that folder's files, such as after fixing 1 folder. An id with no folder gives 404. |
| POST | `/jobs/run?limit=N` | Runs up to N queued jobs. |
| GET | `/fetch` | Counts the journal rows by state, with the size of the queued files and the current limits. |
| POST | `/fetch` | Queues online-only files to read. Body: `{"paths": ["/path/a.txt"], "mode": "temporary"}`. |
| POST | `/fetch/run?limit=N` | Runs up to N journal rows (Windows only). Optional: `free_floor_mb`, `max_file_mb`, `wait_seconds`. Answers with this run's counts and the journal `totals`. |
| GET | `/search` | Searches. Parameters: `q`, `mode`, `ignore_case`, `limit`, `offset`, `sort`, `folder`, `ext` (repeatable), `min_size`, `max_size`, `modified_after`, `modified_before`, `source`, `cloud`. `sort` takes `path` (the default), `name`, `size`, `modified`, each with an optional leading `-` for high to low. A tie falls back to the path, A to Z, so `offset` (the number of matches to skip, 0 by default) pages through a fixed order. `/export` takes `offset` too. |
| GET | `/export?format=csv` | The same search as a CSV or JSON file. |

## Sample export

These lines are pasted from a real run on a made-up folder with 2 files (a letter and a receipt), searching the text for `4417`:

```text
$ curl "http://localhost:8000/export?format=csv&q=4417&mode=regex"
# filescour search: {"filters": {}, "ignore_case": true, "mode": "regex", "query": "4417", "returned": 2, "total": 2}
path,name,ext,size,modified,source,cloud,line,text
/tmp/dsdemo/letters/may.txt,may.txt,txt,68,2026-11-08T23:11:27.779114+00:00,file,local,3,Invoice 4417 attached.
/tmp/dsdemo/receipts/may.csv,may.csv,csv,29,2026-11-08T23:11:27.779114+00:00,file,local,2,"2026-05-01,4417"
```

## Limits today

- The online-only check reads real Windows attributes only when filescour runs on Windows. That code path has not been run yet (the tests here use a stand-in), and the tool has not been tried on a real OneDrive or Dropbox folder.
- Inside WSL, every file on a Windows drive is `unknown`, and its text is not read unless its folder allows it. Reading the Windows attributes from WSL is item 9 in [ROADMAP.md](ROADMAP.md).
- Reading online-only files runs only on Windows, and it uses the OneDrive commands above. It has not been run on Windows yet (the tests use a stand-in), and it is not known whether Dropbox acts on the same commands.
- A down-load run happens inside 1 request to the API, which is slow for many files. A background worker is item 1 in [ROADMAP.md](ROADMAP.md).
- OCR is only as good as the image. Tesseract's own guide, [Improving the quality of the output](https://tesseract-ocr.github.io/tessdoc/ImproveQuality.html), says that it works best at 300 dots per inch or more, and that a page too skewed reads much worse. filescour reads each image as it is, with no straightening or resizing.
- A PDF with text on some pages only is read from its text layer, and its scanned pages are not read with OCR.
- Images and scanned PDFs inside a zip are not read with OCR.
- The older binary Word format (`.doc`) and the other OpenDocument types (`.ods`, `.odp`) have no text reader yet.
- Only `.zip` archives are expanded. A zip inside a zip is listed as an entry, but its own entries are not indexed.
- A zip stores each entry's date and time with no time zone, and filescour reads it as UTC. An entry's date can therefore be off by the time zone offset of the computer that made the zip.
- It has been built and tested on Linux only.

## Where it runs

- The API and the scans run wherever Python 3.11 or later and PostgreSQL run, on the computer that holds the files. Only Linux has been tried.
- The screen is a web page. Any current browser that can reach the API can use it, a phone's included. It was checked at a phone width of 390 pixels, where the page does not scroll sideways.
- The online-only guard and the down-loads work with Windows file attributes only. On Linux and macOS, every file reads as on this disk, except files on a Windows drive seen from WSL.

## Licence

MIT Licence. See [LICENSE](LICENSE).
