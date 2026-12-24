# IBB Quotation Intelligence 0.2

Keeps supplier quotations, compares prices and records what was really bought. Runs on one PC; others use it over the local network.

## Start on Windows
1. Install Python 3.11 or newer from python.org, ticking **Add python.exe to PATH**.
2. Run `run_windows.bat` (the first run needs internet to install the libraries).
3. **On that PC**, open <http://localhost:8088> and create the first user.
4. Other PCs open `http://SERVER-IP:8088`. Allow TCP 8088 in Windows Firewall for the private network only.

## How to use it
1. **Import** a PDF, XLSX or image. Compare the fields with the original, then save.
2. **Compare prices.** The same reference is grouped automatically. Different references are grouped only when you mark them equivalent, after checking technical compatibility.
3. **Quotations → Record purchase** for what you actually ordered and paid.

## What it reads automatically
| File | Result |
|---|---|
| PDF with the columns Désignation / Qté / P.U. HT / % REM / Montant HT / TVA | Header and lines filled in |
| Other text PDF | Some header fields; add lines by hand |
| XLSX with description, quantity and unit price headings (first sheet) | Lines filled in; type the header |
| Scanned PDF or image | Shown for typing by hand (no OCR) |

`.xls` and Word files are not accepted: save them as PDF or XLSX.

## Comparison rules
- Prices are compared only in the same currency and unit. There is no currency conversion.
- A price change is shown only for the same product from the same supplier.
- Savings are per unit, before transport. Expired quotes are flagged.

## Data and backups
Everything is in the `data` folder, which Git ignores. The database is copied to `data/backups` at each start (last 14 kept). Original documents are **not** in that copy, so back up the whole `data` folder to another disk.

## Limits
- All users have the same rights.
- The connection is plain HTTP: use it on a trusted network only, never open it to the internet.
- No AI is used yet.
- A wrong quotation is corrected by deleting it and importing the file again.

## Tests
    pip install -r requirements-dev.txt
    python -m pytest
