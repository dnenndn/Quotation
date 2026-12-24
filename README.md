# IBB Quotation Intelligence 0.3

Keeps supplier quotations, compares prices and records what was really bought. Runs on one PC; others use it over the local network.

## Start on Windows
1. Install Python 3.11 or newer from python.org, ticking **Add python.exe to PATH**.
2. Run `run_windows.bat` (the first run needs internet to install the libraries).
3. **On that PC**, open <http://localhost:8088>.
4. Other PCs open `http://SERVER-IP:8088`. Allow TCP 8088 in Windows Firewall for the private network only.

## How to use it
1. **Import** one or many files, or copy them into `data/inbox` on the server PC while the app runs.
   A document saves itself when every check passes; otherwise it waits under **Import → Waiting for review**.
   Inbox files are moved to `done`, `review` or `failed`.
   **Watched folder** (on the Import screen, set from the server PC): the app reads new PDF, XLSX and image
   files from your own folder and its subfolders, without moving or changing them. The app must be running.
2. **Compare prices.** The same reference is grouped automatically. Different references are grouped only when you mark them equivalent, after checking technical compatibility.
3. **Quotations → Record purchase** for what you actually ordered and paid.

## What it reads automatically
| File | Result |
|---|---|
| PDF with the columns Désignation / Qté / P.U. HT / % REM / Montant HT / TVA | Header and lines filled in |
| PDF with CODE / DESIGNATION / QTE / P.U.V HT / REMISE, including stamp duty | Header and lines filled in |
| Italian/French offer with CODICE / DESCRIZIONE / IMPORTO | Header and lines filled in, in EUR |
| Marked-up PDF (red corrections, crossed-out values) | Printed figures read; always waits for review |
| Any other layout | Read by the local AI if set up, always for review; otherwise add lines by hand |
| XLSX with description, quantity and unit price headings (first sheet) | Lines filled in; type the header |
| Scanned PDF or photo | Read offline by OCR (first 8 pages), then the same rules as above |

`.xls` and Word files are not accepted: save them as PDF or XLSX.

## Local AI (optional, offline)
1. Install [Ollama](https://ollama.com/download).
2. Run `ollama pull qwen3:4b` once (needs internet; about 2.5 GB).

Unknown layouts are then read in the background, one at a time, through `127.0.0.1` only. Values not found in
the document are removed, and nothing read by AI is saved until you confirm it. For another local model, set the
`IBB_AI_MODEL` environment variable. Accuracy and speed depend on the model and the PC.

## Comparison rules
- Prices are compared only in the same currency and unit. There is no currency conversion.
- A price change is shown only for the same product from the same supplier.
- Savings are per unit, before transport. Expired quotes are flagged.

## Data and backups
Everything is in the `data` folder, which Git ignores. The database is copied to `data/backups` at each start (last 14 kept). Original documents are **not** in that copy, so back up the whole `data` folder to another disk.

## Limits
- **There is no sign-in.** Anyone who can reach port 8088 can see, add and delete quotations. To allow only
  the server PC, change `--host 0.0.0.0` to `--host 127.0.0.1` in `run_windows.bat`.
- The connection is plain HTTP: use it on a trusted network only, never open it to the internet.
- Nothing is saved automatically if a field is missing, a total does not add up or the scan is unclear.
  Checks cannot catch every misread reference, so spot-check quotations marked "auto, from scan".
- OCR was tested on clean, straight pages, not on tilted or poor photos.
- Product equivalence is never decided automatically.
- A wrong quotation is corrected by deleting it and importing the file again.

## Tests
    pip install -r requirements-dev.txt
    python -m pytest
