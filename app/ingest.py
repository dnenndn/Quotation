"""Read a document and save it without help when every check passes."""
import hashlib
import json
import logging
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import pymupdf

from . import ai, db, money, readers, rules

MAX_SIZE = 20 * 1024 * 1024
MIN_CONFIDENCE = 0.9
TYPES = {".pdf": (b"%PDF", "application/pdf"), ".xlsx": (b"PK\x03\x04", "application/octet-stream"),
         ".png": (b"\x89PNG", "image/png"), ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
         ".jpeg": (b"\xff\xd8\xff", "image/jpeg")}
lock = threading.Lock()  # one document at a time: OCR and duplicate checks are not parallel-safe
log = logging.getLogger("ibb")


class Refused(ValueError):
    pass


def insert(con, head: dict, document_id: int, user: str) -> int:
    supplier = con.execute("SELECT id FROM suppliers WHERE name=?", (head["supplier"],)).fetchone()
    supplier_id = supplier["id"] if supplier else con.execute(
        "INSERT INTO suppliers(name,tax_id) VALUES(?,?)",
        (head["supplier"], head["supplier_tax_id"] or None)).lastrowid
    quote_id = con.execute(
        """INSERT INTO quotations(supplier_id,number,date,currency,validity_days,total_ht,total_vat,total_ttc,
           transport_terms,payment_terms,document_id,created_by,created_at,stamp_duty)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (supplier_id, head["number"], head["date"], head["currency"], head["validity_days"],
         money.text(head["total_ht"]), money.text(head["total_vat"]), money.text(head["total_ttc"]),
         head["transport_terms"], head["payment_terms"], document_id, user,
         datetime.now().isoformat(timespec="seconds"), money.text(head["stamp_duty"]))).lastrowid
    for line_no, item in enumerate(head["items"], 1):
        key = rules.ref_key(item["reference"])
        product = con.execute("SELECT id FROM products WHERE ref_key=?", (key,)).fetchone() if key else None
        product_id = product["id"] if product else con.execute(
            "INSERT INTO products(ref_key,reference,name,brand) VALUES(?,?,?,?)",
            (key, item["reference"] or None, " ".join(item["description"].split())[:120], item["brand"] or None)
        ).lastrowid
        con.execute(
            """INSERT INTO items(quotation_id,product_id,line_no,reference,description,brand,quantity,unit,
               list_price,discount,unit_price,line_total,vat_rate,availability)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (quote_id, product_id, line_no, item["reference"], item["description"], item["brand"],
             money.text(item["quantity"]), item["unit"], money.text(item["list_price"]),
             money.text(item["discount"]), money.text(item["unit_price"]), money.text(item["line_total"]),
             money.text(item["vat_rate"]), item["availability"]))
    con.execute("UPDATE documents SET status='saved' WHERE id=?", (document_id,))
    return quote_id


def pages_in(content: bytes, ext: str) -> int:
    if ext != ".pdf":
        return 0
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        return min(pdf.page_count, 30)


def ingest(content: bytes, name: str, user: str) -> dict:
    ext = Path(name).suffix.lower()
    if ext not in TYPES:
        raise Refused("Use PDF, XLSX, PNG or JPG. Save .xls and Word files as PDF or XLSX first.")
    if len(content) > MAX_SIZE:
        raise Refused("File is larger than 20 MB")
    # The PDF format allows a few stray bytes before its header.
    if not (b"%PDF" in content[:1024] if ext == ".pdf" else content.startswith(TYPES[ext][0])):
        raise Refused(f"The content of this file is not {ext[1:].upper()}, although its name ends in {ext}. "
                      "Open it, then print or save it as PDF again.")
    digest = hashlib.sha256(content).hexdigest()
    with lock:
        with db.connect() as con:
            known = con.execute("""SELECT d.id, d.message, q.id quote_id, q.number FROM documents d
                LEFT JOIN quotations q ON q.document_id=d.id WHERE d.sha256=?""", (digest,)).fetchone()
        if known:
            if known["quote_id"]:
                return {"status": "duplicate", "document_id": known["id"], "quotation_id": known["quote_id"],
                        "message": f"Already saved as quotation {known['number']}"}
            return {"status": "review", "document_id": known["id"], "message": known["message"]}
        try:
            if ext == ".pdf":
                draft, notes, used_ocr = readers.read_pdf(content)
            elif ext == ".xlsx":
                (draft, notes), used_ocr = readers.read_xlsx(content), False
            else:
                draft, notes, used_ocr = readers.read_image(content)
            pages = pages_in(content, ext)
        except Exception:
            log.exception("Could not read %s", name)
            raise Refused("The file is damaged or password protected and cannot be read") from None
        (db.data_dir() / "documents" / f"{digest}{ext}").write_bytes(content)

        confidence = min((item.pop("confidence", 1.0) for item in draft["items"]), default=1.0)
        marked_up = draft.pop("marked_up", False)
        with db.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            # Reuse the known supplier name when the tax number matches.
            if draft["supplier_tax_id"]:
                supplier = con.execute("SELECT name FROM suppliers WHERE tax_id=?",
                                       (draft["supplier_tax_id"],)).fetchone()
                if supplier:
                    draft["supplier"] = supplier["name"]
            head, errors, warnings = rules.check(con, draft)
            doubts = errors + warnings
            if marked_up:
                doubts.append("Marked-up document")
            if not doubts and (head["total_ht"] is None or head["total_ttc"] is None):
                doubts.append("Totals were not found")
            if not doubts and confidence < MIN_CONFIDENCE:
                doubts.append("Some characters in the scan are unclear: check the references")
            message = "; ".join(notes + doubts) or "Saved automatically"
            # No lines found: an unknown layout. Queue it for the local model.
            queued = "pending" if not draft["items"] else None
            if queued:
                message = "Unknown layout: waiting for local AI reading"
            document_id = con.execute(
                """INSERT INTO documents(sha256,original_name,ext,uploaded_at,uploaded_by,status,message,
                   draft,ocr,auto,ai) VALUES(?,?,?,?,?,'review',?,?,?,?,?)""",
                (digest, name, ext, datetime.now().isoformat(timespec="seconds"), user, message,
                 json.dumps({"draft": draft, "notes": notes, "pages": pages}), int(used_ocr), int(not doubts), queued)
            ).lastrowid
            result = {"status": "review", "document_id": document_id, "message": message}
            if not doubts:
                result.update(status="saved", quotation_id=insert(con, head, document_id, user))
                db.audit(con, user, "save quotation automatically", f"{head['supplier']} {head['number']}")
        return result


# ---------- local AI, for layouts the rules do not know ----------
reading: dict = {}  # the document the model is working on: {document id: start time}


def read_next_with_ai() -> bool:
    """Read one queued document. Returns False when there is nothing to do or Ollama is not ready."""
    with db.connect() as con:
        row = con.execute("""SELECT d.* FROM documents d LEFT JOIN quotations q ON q.document_id=d.id
                             WHERE d.ai='pending' AND q.id IS NULL ORDER BY d.id LIMIT 1""").fetchone()
    if not row:
        return False
    state = ai.status()
    if not (state["running"] and state["installed"]):
        return False
    update = None
    reading[row["id"]] = f"{datetime.now():%H:%M}"
    log.warning("AI reading started: %s", row["original_name"])
    try:
        content = (db.data_dir() / "documents" / f"{row['sha256']}{row['ext']}").read_bytes()
        with lock:  # OCR is shared with imports; the slow model call below is not locked
            pages = readers.page_texts(content, row["ext"])
        if not "".join(pages).strip():
            raise ValueError("No text could be read from this document")
        draft, notes = ai.extract(pages)
        update = ("done", notes, draft, pages_in(content, row["ext"]))
    except ai.Unavailable:
        return False  # stays queued
    except Exception as error:
        log.exception("AI reading failed for %s", row["original_name"])
        message = f"AI could not read it ({error}). Use Review to type the values."
    finally:
        reading.clear()
    log.warning("AI reading finished: %s", row["original_name"])
    with db.connect() as con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute("""SELECT 1 FROM documents WHERE id=? AND ai='pending' AND id NOT IN
                (SELECT document_id FROM quotations WHERE document_id IS NOT NULL)""", (row["id"],)).fetchone():
            return True  # stopped, saved or discarded while the model was working
        if update:
            status, notes, draft, pages = update
            _, errors, warnings = rules.check(con, draft)
            con.execute("UPDATE documents SET ai=?, message=?, draft=?, auto=0 WHERE id=?",
                        (status, "; ".join(notes + errors + warnings),
                         json.dumps({"draft": draft, "notes": notes, "pages": pages}), row["id"]))
        else:
            con.execute("UPDATE documents SET ai='failed', message=? WHERE id=?", (message, row["id"]))
    return True


def ai_worker(stop: threading.Event, every: float = 10) -> None:
    while not stop.wait(every):
        try:
            while not stop.is_set() and read_next_with_ai():
                pass
        except Exception:
            log.exception("AI worker failed")


# ---------- watched folder ----------
def inbox() -> Path:
    root = db.data_dir() / "inbox"
    for folder in (root, root / "done", root / "review", root / "failed"):
        folder.mkdir(exist_ok=True)
    return root


def scan_inbox(settle_seconds: float = 5) -> None:
    root = inbox()
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.name.startswith((".", "~")):
            continue
        try:
            if time.time() - path.stat().st_mtime < settle_seconds:
                continue  # still being copied
            with path.open("rb") as handle:
                content = handle.read(MAX_SIZE + 1)
            try:
                result = ingest(content, path.name, "inbox")
                folder = "review" if result["status"] == "review" else "done"
            except Refused as error:
                log.warning("%s: %s", path.name, error)
                folder = "failed"
            target = root / folder / path.name
            if target.exists():
                target = target.with_name(f"{datetime.now():%Y%m%d-%H%M%S}-{path.name}")
            shutil.move(path, target)
        except Exception:  # one bad or locked file must not stop the watcher
            log.exception("Could not process %s", path.name)


# ---------- the user's own folder: read only, files are never moved or changed ----------
def watched_folder() -> str:
    with db.connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key='watch_folder'").fetchone()
    return row["value"] if row else ""


def set_watched_folder(value: str) -> str:
    value = value.strip().strip('"')  # Windows "Copy as path" adds quotes
    if value:
        folder = Path(value)
        if not folder.is_absolute() or not folder.is_dir():
            raise Refused("That folder does not exist on the server PC. Paste its full path.")
        folder, own = folder.resolve(), db.data_dir().resolve()
        if folder == own or own in folder.parents or folder in own.parents:
            raise Refused("Choose a folder that does not contain, and is not inside, the app's data folder")
        value = str(folder)
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('watch_folder',?)", (value,))
    return value


def scan_watched(settle_seconds: float = 5) -> None:
    folder = watched_folder()
    if not folder or not Path(folder).is_dir():
        return
    with db.connect() as con:
        seen = {r["path"]: (r["size"], r["mtime"]) for r in con.execute("SELECT * FROM watched_files")}
    for path in sorted(Path(folder).rglob("*")):
        if path.suffix.lower() not in TYPES or path.name.startswith((".", "~")):
            continue
        try:
            info = path.stat()
            if not path.is_file() or seen.get(str(path)) == (info.st_size, info.st_mtime):
                continue
            if time.time() - info.st_mtime < settle_seconds:
                continue  # still being copied
            with path.open("rb") as handle:
                content = handle.read(MAX_SIZE + 1)
            error = None
            try:
                ingest(content, path.name, "watched folder")
            except Refused as refused:
                error = str(refused)
            with db.connect() as con:
                con.execute("INSERT OR REPLACE INTO watched_files(path,size,mtime,seen_at,error) VALUES(?,?,?,?,?)",
                            (str(path), info.st_size, info.st_mtime,
                             datetime.now().isoformat(timespec="seconds"), error))
        except Exception:  # locked or unreadable: try again on the next pass
            log.exception("Could not process %s", path)


def watch(stop: threading.Event, every: float = 5) -> None:
    while not stop.wait(every):
        try:
            scan_inbox()
            scan_watched()
        except Exception:
            log.exception("Folder scan failed")
