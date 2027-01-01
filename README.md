# LIBCAT — private library web catalogue

A private website for the library. It lets you browse, search, read and edit the catalogue, and it runs as a single Docker container. It needs no web server in front: a Cloudflare tunnel route such as `libcat.example.com` → `http://localhost:8181` points straight at it.

- **Stack:** Python 3.12, FastAPI, SQLite with FTS5 full-text search, server-rendered pages.
- **Readers:** PDFs open in a reader built on PDF.js. EPUB, MOBI and AZW3 open in foliate-js. CBZ and CBR comics have their own page reader. Images, audio and text open directly.
- **Data:** everything the app keeps lives in `./data`:
  - `library.sqlite` is the database;
  - `covers/` holds cached thumbnails;
  - `own-covers/` holds cover images uploaded in a record's edit view (*Upload cover*);
  - `csv/` holds a CSV copy of the catalogue, rewritten a few seconds after every change.
- **Accounts:** local accounts with argon2 password hashes. There is no self sign-up. Every page and file request is checked against the session, except share links that an administrator makes for single files.

---

## 1. Deploy

You need Docker with the compose plugin on the host machine. The library folder (the Resilio Sync share) must be on the same machine.

```bash
git clone <your-repo-url> /srv/ler
cd /srv/ler
cp .env.example .env
nano .env            # set LIBRARY_PATH, PUID, PGID (see §3)
mkdir -p data
sudo chown "$(grep ^PUID .env | cut -d= -f2):$(grep ^PGID .env | cut -d= -f2)" data   # Linux only
docker compose up -d --build
```

You can also copy the folder over with `rsync`/`scp` instead of using git. The repository holds no data and no secrets.

### Load the catalogue (first time only)

Copy the catalogue database made by the libcat scripts into `./data`, then import it:

```bash
cp /path/to/catalog.sqlite data/catalog.sqlite
docker compose exec libcat python -m app.cli import-catalog /data/catalog.sqlite
```

The import loads works, files, series, themes, alternative copies and the extracted text. It then builds the search index and writes the CSVs. Run it again with `--replace` to start over from a new catalogue; this erases any edits made on the site. After the first import, the website itself is the master copy.

The catalogue's file paths are relative to the library root, so they work unchanged on the new machine.

### Create the first administrator

```bash
docker compose exec -it libcat python -m app.cli create-admin yourname
```

It asks for the password (at least 10 characters) in the terminal, so the password never appears in a file or in your shell history. Add more people afterwards in **Settings › Users** on the site.

### Cloudflare tunnel

In Zero Trust › Networks › Tunnels › *your tunnel* › Public hostnames, add (with your own subdomain and domain):

| Subdomain | Domain | Service |
|---|---|---|
| `libcat` | `example.com` | `HTTP` → `localhost:8181` |

The container is published only on `127.0.0.1:8181`, so other machines on the LAN cannot reach it. The only way in from outside is the tunnel.

- Keep `COOKIE_SECURE=1`. Visitors reach the site over HTTPS at Cloudflare.
- For a quick test from the host itself over `http://localhost:8181`, set `COOKIE_SECURE=0` temporarily, because browsers won't keep a secure cookie on plain http.

Then open your hostname (e.g. https://libcat.example.com), sign in, and visit **Settings › Diagnostics**. Every line should show ✓.

---

## 2. Update

```bash
cd /srv/ler
git pull
docker compose up -d --build
```

The database schema migrates itself at start-up. Your data in `./data` is untouched.

---

## 3. File permissions

The app reads, renames and moves files inside the library. Deleted files go to the library's `_BIN` folder; nothing is deleted outright except by **Empty BIN**, which asks you to type a confirmation.

The container runs as `PUID:PGID` from `.env`. Set them to the user that owns the library files, normally the user Resilio Sync runs as:

```bash
stat -c '%U %u:%g' /srv/Biblioteca     # owner name and uid:gid of the library folder
id -u rslsync; id -g rslsync           # or ask the Resilio user directly
```

- That user needs read/write on the library tree and on `./data`.
- **Search fields of the lists** (*Reading*, series, authors, themes, tags) look at every field of the records, not at the text of the documents. Authors, themes and tags are found by name first; when no name matches, those of the matching records are shown.
- **Lists of authors, themes and tags** sort alphabetically or by record count; authors also by date added, year published, your own recent reading and (administrators) recent share links. For that, the app keeps the last time each user opened each record in the reader (table `reads`), besides the reading positions described under *Everyday use*.
- **Settings › Diagnostics** probes each place: it creates, renames, reads and deletes a small hidden file in the library root, an area folder, `_BIN`, `data/`, `covers/` and `csv/`. It also reads a sample of 50 catalogued files.
- If a probe fails, fix the ownership of that path, or the PUID/PGID, and reload the page.

Renames and moves sync to the other Resilio peers like any other change. Resilio's own `.sync` folder and other dot-files are ignored.

### macOS (Docker Desktop), library on another disk or a network share

A library such as `/Volumes/OTTO/Biblioteca` works as long as Docker Desktop is allowed to reach it:

1. **Docker Desktop › Settings › Resources › File sharing** must list `/Volumes` (it does by default). If you removed it, add it back and choose *Apply & restart*.
2. **macOS privacy:** the first time the container touches the disk, macOS asks whether Docker may access files on a removable or network volume. Click *Allow*. If you missed the prompt, go to **System Settings › Privacy & Security › Files and Folders › Docker** and turn on *Removable Volumes* or *Network Volumes*, depending on the disk. Turning on *Full Disk Access* for Docker also works.
3. **Ownership:** Docker Desktop runs every container file operation as the Mac user running Docker, so PUID/PGID don't matter. The library only needs to be writable by that Mac user in Finder. For a disk formatted APFS or Mac OS Extended, ticking *Ignore ownership on this volume* in the disk's Get Info window avoids surprises. exFAT disks have no owners at all.
4. **The disk must be mounted before the container starts.** The compose file refuses to start the container when `LIBRARY_PATH` doesn't exist, instead of creating an empty folder. After mounting the disk, run `docker compose up -d`.
5. **Keep `./data` on the internal disk.** The SQLite database must not live on a network share.

Then open **Settings › Diagnostics**: the read/write/delete probes for the library root, an area folder and `_BIN` should all show ✓.


---

## 4. Everyday use

- **Browse and search:**
  - The side rail has Everything / Non-fiction / Fiction, series, folders, file-type chips, and theme and tag checklists.
  - The search box at the top does quick full-text search; **Advanced** opens field-by-field search with year and date-added ranges.
  - Quick search syntax: `"exact phrase"`, `-exclude`; the last word matches as a prefix.
- **Records:**
  - View mode shows an APA 7 citation (click it to copy), plus each file's path relative to the library root.
  - Admins switch to **Edit** to change fields, themes and tags, rename files to the standard name, attach or detach files, send files to the BIN, or delete the record.
- **Reading:** PDFs in a reader built on PDF.js, with contents, search and zoom (*Print view* opens the browser's own viewer); EPUB, MOBI, AZW3 and FB2 in a reader with contents, text size, font, line spacing, one or two columns, page width, paged or scrolled layout, justification, tone (light, sepia, gray, dark, black) and brightness; CBZ/CBR comics page by page or as a scroll.
- **Dashboard:** the first page shows up to six publications the user is reading, the six latest records and, for administrators and contributors, an overview of what needs attention in the parts they can open (import folder, imports to approve, review queue, missing and unlinked files, BIN, duplicate authors, hidden records and, for administrators, errors). By default the shared yearly login has no dashboard and no *Folders* view, sees no file names or paths on the pages, and starts at *Everything* (`/all`).
- **Reading positions:** each user's place in every PDF, book, comic, web page, text or audio file is kept on the server (table `progress`), so a file opens where they left it on any device. A record counts as being read once the user is past page 2 (e-books: about 1,500 characters a page; saved web pages and text: a screen a page); PDFs, comics and images of one or two pages are marked as read when opened. The record page shows the status above the *Read* button: unread, the percentage, or read. **Reading** in the side rail lists what they are reading or have read, with search, order by last read or progress, and *Mark as read* or *unread* for one or several records, which can be undone. The shared yearly login stores none of this.
- **Main file:** the arrow beside another file of a record makes it the main file, the one the *Read* button opens. Everyone's reading progress in the old main file is discarded, after a warning.
- **Export:** *Export or delete…* above a filtered list exports exactly those results. Settings › Export offers the full `works.csv` and `files.csv`. A copy is also kept up to date in `data/csv/`.
- **Highlight colour:** each user picks their own on the Account page (default `#ff3c00`); darker and lighter shades are derived for the light and dark themes so text stays readable, and the backgrounds and grays of both themes take its hue: cold, warm or, with a gray, neutral (`app/palette.py`). *Revert to default* brings back the original colours, warm off-white in light mode and near-black in dark mode.
- **Settings:**
  - Settings has its own side navigation, one task per page. The overview shows the totals and, for administrators, graphs of the activity (changes over time, by kind and by user) for a period and for everyone or one user, with links to each user's history. Others who can open the settings see the graphs for their own changes only.
  - **Catalog:** add records (upload files, process the import folder, or make an empty record); **imports** waiting for approval; the **review queue** (edit title, authors, year, type and form of many records at once, mark them reviewed, rename their files); unlinked and missing files; file types; export; maintenance (scan, covers, themes, search index, CSV, and shortcuts to hidden records, records with missing files and records without a file); share links; the BIN.
  - **Classification:** **author names** (finds the same person spelled in different ways and merges the spellings), themes and tags.
  - **Users:** accounts, adding a user, failed sign-ins, and the **yearly subscription** (below).
  - **System:** diagnostics (permission probes, tools, database integrity), errors and messages, activity (an audit trail of every change, for everyone or one user), options (site title, citation style, weekly reminder).
  - Making records from unlinked files runs the same analysis as uploads (below); when approved, the files move to their subject folder with the standard name (you can untick this to leave them where they are).

Every account has a profile, which says what it can open and do. Three are built in: readers browse and read but cannot see hidden (personal) records, contributors also have part of the settings, and administrators can see and do everything.

**Profiles and permissions.** Under **Settings › Profiles**, administrators change the reader and contributor profiles and add new ones, by ticking permissions for each section of the site, for records (hidden ones and notes, editing, files, deleting, sharing) and for each page of the settings. Under **Settings › Accounts**, the key button sets exceptions for one person, which add to or take away from the profile. Changes apply at once. Some permissions need another: the *BIN*, *Maintenance*, *Diagnostics*, *Errors and messages* and *Activity* show names of hidden records, so they need *Hidden records and notes*. Every account can open *Everything*, the search and the records; a file that opens in the site reaches the reader's browser even without *Download files*. Accounts and profiles are always for administrators only, and an administrator's permissions cannot be reduced, so that no one can lock the library or give themselves more. The permissions are listed in `app/access.py`.

**Contributors.** By default they have the settings except *Users*, *System*, *Maintenance*, *Share links* and the *BIN*. So they can approve or reject imports, work through the review queue, delete records (their files go to the BIN, which only administrators can see and empty), and manage author names, themes and tags. Under *Add records* they have only the upload area. Each finished upload goes to the library folder `_IMPORT` as `<username> - <file name>`, is analysed like any other import, and waits under **Settings › Imports** marked *sent by …*; the prefix is not used in the analysis and disappears when the file is approved. They can open and edit the records of imports, but not those already in the catalog, other than in the review queue. Hidden records, imports proposed as hidden and files in the *Personal* folder do not appear on any of their pages or exports, and notes are left out. Give the role when adding a user, or change it in the accounts table.

**Weekly reminder.** Settings › Options › *Weekly reminder* emails one address on the chosen day and time with the number of files waiting for approval (on the Imports page, or still unprocessed in `_IMPORT`) and a link to them; no file names or titles are sent, and no email goes out when nothing is waiting. It needs a mail server, set in `.env` (the password is never stored in the database or shown):

```
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_SECURITY=starttls     # or ssl (usually port 465), or none
SMTP_USER=libcat@example.com
SMTP_PASSWORD='app password'
SMTP_FROM=libcat@example.com
TIMEZONE=Europe/Lisbon     # for the reminder's day and time
```

Then `docker compose up -d` and use **Save and send a test**. If a reminder cannot be sent, it is tried again every half hour for a day, and the page shows the error.

**Share links.** On a public record, the share icon next to a file (for administrators, or with the permission) makes a link that downloads that one file without signing in. The link is copied and shown once (only a hash is stored), and expires after 30 days by default. Settings › Share links lists every link with its download count, for everyone or for the user who made them, can revoke links and sets how long new links last. Hidden records cannot be shared; each download is recorded in Activity.

**Yearly subscription.** Settings › Accounts can turn on one shared reader login for many people. Its username is the current year (`2026`), and the password is shown there with a copy button and a **Generate new password** button (which signs everyone out of it). On 1 January the new year's login is created with a new password and those of earlier years are deleted; what they did stays in the activity log. An earlier year's login that is still listed can also be deleted under Accounts. The switch happens at midnight on the container's clock (UTC), which in winter is also midnight in Lisbon. The shared login cannot change its password. What it can open is set in its own profile (*Yearly subscription*), which never includes settings, editing, hidden records or a reading list; by default it has no *Series & collections* page either. After each sign-in a message (in Portuguese, `app/templates/welcome.html`) explains the shared access, and nothing opens until the person confirms it. Files do not open in the site, they can only be downloaded, up to 10 a day for everyone together (`DAILY_DOWNLOADS` in `app/auth.py`); every request for a file counts, and the count starts again at midnight in Lisbon. The account page shows how many are left. Four-digit usernames are reserved for it.

**Adding files.** Settings › Add records has three ways in, all ending in **Settings › Imports**:
- **Upload:** drop files on the page or browse for them. Files are sent in pieces of 16 MB, so files larger than Cloudflare's 100 MB request limit work too (up to `UPLOAD_MAX_MB`). Uploads wait in `data/incoming/`, outside the library, until approved.
- **Import folder:** put files in the library folder `_IMPORT` (e.g. through the synced library) and press *Process import folder*. Best for many or very large files. The scan never catalogues `_IMPORT`. The folder is always there: the app makes it at start and keeps it when it is empty.
- **Unlinked files:** *Create a record for each* sends them through the same steps.

Each file is analysed in the background, one at a time:
- the file type is checked against its contents (programs, plain zip archives and damaged files are refused);
- exact copies (checksum) of library files or other imports, and probable duplicates (same DOI, same ISBN, or nearly the same title and author) are flagged in red;
- details come from EPUB metadata, the file name when it follows *Author - Year - Title*, PDF properties, and the first pages' text; scanned PDFs are read with OCR (Tesseract, English and Portuguese);
- a DOI or ISBN on the first pages is looked up at Crossref, Open Library or Google Books, and the result is used only if its title matches the document. Only the identifier is sent;
- themes come from the existing theme keyword lists, tags reuse existing tags, series are matched to existing ones (“Vol. 2”, “#57”, EPUB series); likely personal documents (invoices, certificates…) are proposed as hidden in *90 Personal*.

Imports are invisible to readers and left out of lists, counts, exports, author suggestions and share links. On the Imports page each row shows the proposed record, a confidence and the warnings, with **Approve**, **Edit** and **Reject**; **Edit selected** makes the same change to all ticked rows (authors, year, type, form, area, publisher, journal, volume, language, series, visibility, tags, keywords, themes), leaving empty fields as they are; a probable duplicate can instead be **added as another version** of the existing record. **Approve all** leaves out duplicates and analyses below 50 %. Approving moves the file into its subject folder (or its series' folder) under the standard name; rejecting moves it to `_BIN/rejected imports/`.

**Fill from reference.** In a record's edit view (imports, records in review, records without DOI/ISBN), paste a DOI, an ISBN, an EAN (the number under the barcode), an ASIN (or the Amazon link) or an APA 7 reference and press *Look up*. A book's EAN is its ISBN; a magazine's (977…) gives its ISSN, looked up at Crossref and Wikidata; other products, such as comics, are looked up at UPCitemdb (free, about 100 lookups a day), which gives only a shop title. An ASIN of a printed book is its ISBN-10; those of Kindle and Audible editions (B0…) are looked up at Audible, Open Library and Goodreads, never at Amazon, and Goodreads gives only title and authors. The fields found are shown next to the current ones; *Fill empty fields* or *Replace ticked fields* fills the form, and nothing is saved until you press Save (or *Save and approve* for an import).

**OCR for scans.** Settings › Maintenance › *Read scanned PDFs (OCR)* reads the first pages of PDFs without text, so they can be found by search. It takes about 10–20 seconds per file and does not change the files.

**Subject folders** carry the name only (*Design & HCI*), without numbers. A library that still has numbered folders (*03 Design & HCI*) keeps using them until **Settings › Maintenance › Remove folder numbers** renames them and updates the catalog.

**Summary.** Each record has an optional summary, written in its edit view. It appears just above the files, for readers too, only when it has text; long ones show six lines and a *Read full summary* link. Search finds its words and the CSV exports include it.

Imports fill it in by themselves, copying text that already exists (nothing is generated):

1. from the file: a labelled abstract near the start of a PDF or text file, the description inside an EPUB, or the abstract or description a saved web page gives for itself;
2. by DOI: Crossref, the publisher's page the DOI leads to, DataCite, OpenAlex, Europe PMC;
3. by ISBN: Open Library, then Google Books. For PDF books this goes before the file.

A text that looks cut off, badly scanned or foreign to the document is left out, so some records stay without one. The import shows where the summary came from; check it in the edit view before approving. Documents that look personal get none, and a summary already written is never replaced. *Fill from reference* offers the published one too.

Only the DOI or ISBN is sent. The publisher's site sees a visit from the server's address, as with any web page; sites that refuse automated visits are left alone, and addresses inside your own network are never followed.

**Source links.** Saved web pages (HTML) that name their own address get a *Source* link in the record's details. Every HTML import, and every HTML file attached to a record without one, is searched for it: notes left by the program that saved the page, canonical and sharing tags, structured data, and links within the page. If there is none, the import says so and you can type it in. It can be edited; Settings › Maintenance › *Find source links* fills it for older records.

**Saved web pages in the reader.** The page is shown with its original styles, images and fonts, which the reader's browser fetches from the original site (https only, without telling it where the request comes from). That needs a *Source* link, or full addresses in the file. Scripts, forms and frames stay off, links open in a new tab, and the file on disk is never changed. If the original site is gone or refuses, the page appears in plain layout.

Files dropped straight into the library still appear after **Settings › Maintenance › Scan library**, under *Unlinked files*. Files moved outside the site are followed by name and size.

---

## 5. Backups

Everything is in `./data`. A consistent copy while the app is running:

```bash
docker compose exec libcat python -c "import sqlite3; s=sqlite3.connect('/data/library.sqlite'); d=sqlite3.connect('/data/backup.sqlite'); s.backup(d)"
```

Then copy `data/backup.sqlite` and `data/own-covers/` (plus `data/csv/` if you want the CSVs) somewhere safe. The `covers/` folder is a cache and is rebuilt on demand.

---

## 6. Command line

Run these as `docker compose exec libcat python -m app.cli <command>`:

| Command | What it does |
|---|---|
| `create-admin NAME` | new administrator (asks for the password) |
| `set-password NAME` | reset a password (also the way back in if you lock yourself out) |
| `list-users` | accounts, roles, last sign-in |
| `import-catalog PATH [--replace]` | load a libcat `catalog.sqlite` |
| `scan` | look for new, moved and missing files |
| `covers` | generate all missing covers now (otherwise they are made when first shown) |
| `themes` | re-run keyword theme assignment for works without themes |
| `reindex` | rebuild the full-text index |
| `csv` | rewrite `data/csv/*.csv` |

Logs: `docker compose logs -f libcat`. Warnings and errors are also shown in Settings › Errors and messages.

---

## 7. Configuration (`.env`)

| Variable | Default | |
|---|---|---|
| `LIBRARY_PATH` | — | host path of the library, mounted at `/library` |
| `PUID` / `PGID` | 1000 | user the container runs as (see §3) |
| `PORT` | 8181 | host port, bound to 127.0.0.1 only |
| `SITE_TITLE` | LIBCAT | also editable in Settings › Options |
| `MEM_LIMIT` | 512m | upper memory limit for the container |
| `COOKIE_SECURE` | 1 | `0` only for plain-http local testing |
| `SESSION_DAYS` | 30 | how long a sign-in lasts |
| `UPLOAD_MAX_MB` | 2048 | largest file accepted by upload |
| `IMPORT_NAME` | _IMPORT | library folder for files to import |

Sign-in is rate-limited:
- 5 failed attempts per user and address, or 20 per address, within 15 minutes;
- the visitor's address comes from Cloudflare's `CF-Connecting-IP` header.

---

## 8. Local development (without Docker)

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
export DATA_DIR=$PWD/data-dev LIBRARY_ROOT=/path/to/a/COPY/of/the/library COOKIE_SECURE=0
.venv/bin/python -m app.cli import-catalog ../data/catalog.sqlite
.venv/bin/python -m app.cli create-admin dev
.venv/bin/uvicorn app.main:app --port 8181 --reload --reload-dir app
```

On macOS, an instant copy-on-write clone of the library, safe for testing renames and deletions, takes one command: `cp -Rc ~/Biblioteca /tmp/testlib`.

These test scripts run against a running dev instance:
- `tests/smoke.py` requests every page;
- `tests/dashboard.py` checks the first page for each kind of user;
- `tests/access.py` checks that each permission opens its own pages and nothing else;
- `tests/write_flow.py` edits, renames, bins, scans and deletes. It refuses to run unless LIBRARY_ROOT looks like a test copy.

Third-party code and fonts: see `VENDOR.md`.
