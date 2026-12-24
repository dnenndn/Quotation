import json
import os
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

import pymupdf
from fastapi import Body, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import ai, auth, db, ingest, money, rules

STATIC = Path(__file__).parent / "static"

db.init()
db.backup()


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = threading.Event()
    if os.environ.get("IBB_WATCH") != "0":
        ingest.inbox()
        threading.Thread(target=ingest.watch, args=(stop,), daemon=True).start()
        threading.Thread(target=ingest.ai_worker, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="IBB Quotation Intelligence", version="0.3.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
User = Depends(auth.current_user)


@app.middleware("http")
async def protect(request: Request, call_next):
    # Other web sites cannot send this custom header, which blocks cross-site requests.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-ibb") != "1":
        return JSONResponse({"detail": "Request refused"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    if not request.url.path.startswith("/api/documents/"):
        response.headers["Content-Security-Policy"] = "default-src 'self'; object-src 'none'; base-uri 'none'"
    return response


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


# ---------- users ----------
def is_local(request: Request) -> bool:
    return bool(request.client) and request.client.host in ("127.0.0.1", "::1")


def sign_in(response: Response, con, name, password, address):
    token = auth.check_login(con, name, password, address)
    response.set_cookie("ibb_session", token, httponly=True, samesite="strict", max_age=auth.SESSION_SECONDS)


@app.get("/api/session")
def session(request: Request):
    with db.connect() as con:
        needs_setup = not con.execute("SELECT 1 FROM users").fetchone()
    try:
        user = auth.current_user(request)
    except HTTPException:
        user = None
    return {"user": user, "needs_setup": needs_setup, "local": is_local(request)}


@app.post("/api/setup")
def setup(request: Request, response: Response, body: dict = Body(...)):
    if not is_local(request):
        raise HTTPException(403, "Create the first user on the server PC itself, at http://localhost:8088")
    name, password = str(body.get("name", "")), str(body.get("password", ""))
    with db.connect() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM users").fetchone():
            raise HTTPException(409, "Already set up")
        auth.create_user(con, name, password)
        sign_in(response, con, name, password, request.client.host)
    return {"ok": True}


@app.post("/api/login")
def login(request: Request, response: Response, body: dict = Body(...)):
    with db.connect() as con:
        sign_in(response, con, str(body.get("name", "")), str(body.get("password", "")),
                request.client.host if request.client else "?")
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    auth.sessions.pop(request.cookies.get("ibb_session", ""), None)
    response.delete_cookie("ibb_session")
    return {"ok": True}


@app.post("/api/users")
def add_user(body: dict = Body(...), user: str = User):
    with db.connect() as con:
        auth.create_user(con, str(body.get("name", "")), str(body.get("password", "")))
        db.audit(con, user, "add user", str(body.get("name", "")))
    return {"ok": True}


# ---------- import ----------
@app.post("/api/documents")
def upload(file: UploadFile = File(...), user: str = User):
    name = Path((file.filename or "").replace("\\", "/")).name
    try:
        return ingest.ingest(file.file.read(ingest.MAX_SIZE + 1), name, user)
    except ingest.Refused as error:
        raise HTTPException(400, str(error))


@app.get("/api/watch")
def watch_status(request: Request, user: str = User):
    folder = ingest.watched_folder()
    with db.connect() as con:
        rows = con.execute("SELECT path, error FROM watched_files").fetchall()
    inside = [r for r in rows if folder and Path(folder) in Path(r["path"]).parents]
    return {"folder": folder, "found": bool(folder) and Path(folder).is_dir(), "can_change": is_local(request),
            "processed": len(inside),
            "failed": [{"file": r["path"], "error": r["error"]} for r in inside if r["error"]]}


@app.put("/api/watch")
def set_watch(request: Request, body: dict = Body(...), user: str = User):
    if not is_local(request):
        raise HTTPException(403, "Change the watched folder on the server PC, at http://localhost:8088")
    try:
        folder = ingest.set_watched_folder(str(body.get("folder", "")))
    except ingest.Refused as error:
        raise HTTPException(400, str(error))
    with db.connect() as con:
        db.audit(con, user, "watched folder", folder or "(none)")
    return {"folder": folder}


@app.get("/api/documents")
def waiting(user: str = User):
    with db.connect() as con:
        rows = con.execute("""SELECT d.id document_id, d.original_name, d.uploaded_at, d.message, d.ai FROM documents d
            LEFT JOIN quotations q ON q.document_id=d.id WHERE q.id IS NULL ORDER BY d.id DESC""").fetchall()
    return {"inbox": str(ingest.inbox()), "waiting": [dict(r) for r in rows]}


@app.get("/api/ai")
def ai_status(user: str = User):
    return ai.status()


@app.post("/api/documents/{document_id}/ai")
def queue_ai(document_id: int, user: str = User):
    with db.connect() as con:
        changed = con.execute("""UPDATE documents SET ai='pending', message='Waiting for local AI reading'
            WHERE id=? AND id NOT IN (SELECT document_id FROM quotations WHERE document_id IS NOT NULL)""",
                              (document_id,)).rowcount
    if not changed:
        raise HTTPException(404, "No unsaved document with that number")
    return {"ok": True}


@app.get("/api/documents/{document_id}/review")
def review(document_id: int, user: str = User):
    with db.connect() as con:
        row = con.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row or not row["draft"]:
        raise HTTPException(404, "Document not found")
    return {"document_id": document_id, "ext": row["ext"]} | json.loads(row["draft"])


@app.delete("/api/documents/{document_id}")
def discard(document_id: int, user: str = User):
    with db.connect() as con:
        row = con.execute("""SELECT d.* FROM documents d LEFT JOIN quotations q ON q.document_id=d.id
                             WHERE d.id=? AND q.id IS NULL""", (document_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No unsaved document with that number")
        con.execute("DELETE FROM documents WHERE id=?", (document_id,))
        db.audit(con, user, "discard document", row["original_name"])
    (db.data_dir() / "documents" / f"{row['sha256']}{row['ext']}").unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/documents/{document_id}/pages/{number}")
def document_page(document_id: int, number: int, user: str = User):
    with db.connect() as con:
        row = con.execute("SELECT * FROM documents WHERE id=? AND ext='.pdf'", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    with pymupdf.open(db.data_dir() / "documents" / f"{row['sha256']}.pdf") as pdf:
        if not 1 <= number <= min(pdf.page_count, 30):
            raise HTTPException(404, "Page not found")
        image = pdf[number - 1].get_pixmap(dpi=110).tobytes("png")
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@app.get("/api/documents/{document_id}")
def document(document_id: int, user: str = User):
    with db.connect() as con:
        row = con.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return FileResponse(db.data_dir() / "documents" / f"{row['sha256']}{row['ext']}",
                        media_type=ingest.TYPES[row["ext"]][1], filename=row["original_name"],
                        content_disposition_type="attachment" if row["ext"] == ".xlsx" else "inline")


@app.post("/api/check")
def check(body: dict = Body(...), user: str = User):
    with db.connect() as con:
        _, errors, warnings = rules.check(con, body)
    return {"errors": errors, "warnings": warnings}


@app.post("/api/quotations")
def save(body: dict = Body(...), user: str = User):
    draft = body.get("draft") if isinstance(body.get("draft"), dict) else {}
    with db.connect() as con:
        con.execute("BEGIN IMMEDIATE")
        head, errors, warnings = rules.check(con, draft)
        document_row = con.execute("SELECT id FROM documents WHERE id=?", (body.get("document_id"),)).fetchone()
        if not document_row:
            errors.append("The original document is missing: upload it again")
        elif con.execute("SELECT 1 FROM quotations WHERE document_id=?", (document_row["id"],)).fetchone():
            errors.append("This document is already saved")
        if errors or (warnings and body.get("accept_warnings") is not True):
            return JSONResponse({"errors": errors, "warnings": warnings}, status_code=422)
        quote_id = ingest.insert(con, head, document_row["id"], user)
        db.audit(con, user, "save quotation", f"{head['supplier']} {head['number']}"
                 + (f"; accepted warnings: {' | '.join(warnings)}" if warnings else ""))
    return {"id": quote_id}


# ---------- reading ----------
@app.get("/api/quotations")
def quotations(user: str = User):
    with db.connect() as con:
        rows = con.execute("""SELECT q.*, s.name supplier, COUNT(i.id) lines, d.auto, d.ocr FROM quotations q
            JOIN suppliers s ON s.id=q.supplier_id LEFT JOIN items i ON i.quotation_id=q.id
            LEFT JOIN documents d ON d.id=q.document_id
            GROUP BY q.id ORDER BY q.date DESC, q.id DESC""").fetchall()
    return [dict(r) | rules.expiry(r["date"], r["validity_days"]) for r in rows]


@app.get("/api/quotations/{quote_id}")
def quotation(quote_id: int, user: str = User):
    with db.connect() as con:
        row = con.execute("""SELECT q.*, s.name supplier FROM quotations q JOIN suppliers s ON s.id=q.supplier_id
                             WHERE q.id=?""", (quote_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Quotation not found")
        items = [dict(i) for i in con.execute("SELECT * FROM items WHERE quotation_id=? ORDER BY line_no",
                                              (quote_id,))]
    return dict(row) | rules.expiry(row["date"], row["validity_days"]) | {"items": items}


@app.delete("/api/quotations/{quote_id}")
def delete_quotation(quote_id: int, user: str = User):
    with db.connect() as con:
        row = con.execute("SELECT number FROM quotations WHERE id=?", (quote_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Quotation not found")
        if con.execute("""SELECT 1 FROM purchases p JOIN items i ON i.id=p.item_id
                          WHERE i.quotation_id=?""", (quote_id,)).fetchone():
            raise HTTPException(409, "Purchases are recorded on this quotation. Delete them first.")
        con.execute("""UPDATE documents SET status='review', auto=0, message='Quotation deleted: check and save again'
                       WHERE id=(SELECT document_id FROM quotations WHERE id=?)""", (quote_id,))
        con.execute("DELETE FROM quotations WHERE id=?", (quote_id,))
        con.execute("DELETE FROM products WHERE id NOT IN (SELECT product_id FROM items)")
        drop_small_groups(con)
        db.audit(con, user, "delete quotation", row["number"])
    return {"ok": True}


@app.get("/api/comparison")
def comparison(user: str = User):
    with db.connect() as con:
        return rules.comparison(con)


@app.get("/api/dashboard")
def dashboard(user: str = User):
    with db.connect() as con:
        blocks = rules.comparison(con)
        quotes = con.execute("""SELECT q.id, q.number, q.date, q.validity_days, s.name supplier
                                FROM quotations q JOIN suppliers s ON s.id=q.supplier_id""").fetchall()
        purchases = list_purchases(con)
        suppliers = con.execute("SELECT COUNT(DISTINCT supplier_id) FROM quotations").fetchone()[0]
        to_review = con.execute("""SELECT COUNT(*) FROM documents d LEFT JOIN quotations q ON q.document_id=d.id
                                   WHERE q.id IS NULL""").fetchone()[0]
    expiring = [dict(q) | rules.expiry(q["date"], q["validity_days"]) for q in quotes]
    spend: dict = {}
    for p in purchases:
        total = spend.setdefault(p["currency"], [money.parse("0"), money.parse("0")])
        total[0] += money.parse(p["total"])
        total[1] += money.parse(p["below_quote"])
    return {"quotations": len(quotes), "suppliers": suppliers, "to_review": to_review,
            "expiring": [q for q in expiring if q["status"] == "expiring"],
            "expired": sum(q["status"] == "expired" for q in expiring),
            "savings": [{"products": b["products"]} | s for b in blocks for s in b["savings"]],
            "spend": [{"currency": c, "total": money.text(t), "below_quote": money.text(s)}
                      for c, (t, s) in spend.items()]}


# ---------- equivalents (approved by a person, never automatic) ----------
def drop_small_groups(con):
    small = "SELECT g.id FROM groups g LEFT JOIN products p ON p.group_id=g.id GROUP BY g.id HAVING COUNT(p.id)<2"
    ids = [r[0] for r in con.execute(small)]
    for group_id in ids:
        con.execute("UPDATE products SET group_id=NULL WHERE group_id=?", (group_id,))
        con.execute("DELETE FROM groups WHERE id=?", (group_id,))


@app.post("/api/equivalents")
def approve_equivalent(body: dict = Body(...), user: str = User):
    ids = body.get("product_ids")
    if not (isinstance(ids, list) and len(set(ids)) >= 2 and all(isinstance(i, int) for i in ids)):
        raise HTTPException(400, "Select at least two products")
    note = str(body.get("note") or "").strip()
    with db.connect() as con:
        marks = ",".join("?" * len(set(ids)))
        rows = con.execute(f"SELECT id, group_id, name FROM products WHERE id IN ({marks})", list(set(ids))).fetchall()
        if len(rows) != len(set(ids)):
            raise HTTPException(404, "Product not found")
        old = [r["group_id"] for r in rows if r["group_id"]]
        old_notes = [r[0] for g in set(old) for r in con.execute("SELECT note FROM groups WHERE id=?", (g,)) if r[0]]
        group_id = con.execute("INSERT INTO groups(note,approved_by,approved_at) VALUES(?,?,?)",
                               (" / ".join(old_notes + ([note] if note else [])), user,
                                datetime.now().isoformat(timespec="seconds"))).lastrowid
        for row in rows:
            con.execute("UPDATE products SET group_id=? WHERE id=?", (group_id, row["id"]))
        for g in set(old):
            con.execute("UPDATE products SET group_id=? WHERE group_id=?", (group_id, g))
            con.execute("DELETE FROM groups WHERE id=?", (g,))
        db.audit(con, user, "approve equivalents", " = ".join(r["name"] for r in rows) + f" ({note})")
    return {"ok": True}


@app.delete("/api/equivalents/{product_id}")
def remove_equivalent(product_id: int, user: str = User):
    with db.connect() as con:
        con.execute("UPDATE products SET group_id=NULL WHERE id=?", (product_id,))
        drop_small_groups(con)
        db.audit(con, user, "remove equivalent", str(product_id))
    return {"ok": True}


# ---------- actual purchases ----------
def list_purchases(con) -> list[dict]:
    rows = con.execute("""SELECT p.*, i.unit_price quoted_price, i.description, i.reference, q.number quotation,
        q.currency, s.name supplier FROM purchases p JOIN items i ON i.id=p.item_id
        JOIN quotations q ON q.id=i.quotation_id JOIN suppliers s ON s.id=q.supplier_id
        ORDER BY p.ordered_on DESC, p.id DESC""").fetchall()
    result = []
    for row in rows:
        quantity, price = money.parse(row["quantity"]), money.parse(row["unit_price"])
        result.append(dict(row) | {
            "total": money.text(quantity * price),
            "below_quote": money.text(quantity * (money.parse(row["quoted_price"]) - price))})
    return result


@app.get("/api/purchases")
def purchases(user: str = User):
    with db.connect() as con:
        return list_purchases(con)


@app.post("/api/purchases")
def add_purchase(body: dict = Body(...), user: str = User):
    try:
        ordered_on = date.fromisoformat(str(body.get("ordered_on"))).isoformat()
        quantity, price = money.parse(body.get("quantity")), money.parse(body.get("unit_price"))
    except ValueError:
        raise HTTPException(400, "Check the date, quantity and price")
    if not quantity or quantity <= 0 or price is None or price < 0:
        raise HTTPException(400, "Quantity must be above zero and a price is required")
    with db.connect() as con:
        item = con.execute("SELECT id FROM items WHERE id=?", (body.get("item_id"),)).fetchone()
        if not item:
            raise HTTPException(404, "Quotation line not found")
        con.execute("""INSERT INTO purchases(item_id,ordered_on,quantity,unit_price,po_number,note,created_by)
                       VALUES(?,?,?,?,?,?,?)""",
                    (item["id"], ordered_on, money.text(quantity), money.text(price),
                     str(body.get("po_number") or "").strip(), str(body.get("note") or "").strip(), user))
        db.audit(con, user, "record purchase", f"line {item['id']}: {quantity} at {price}")
    return {"ok": True}


@app.delete("/api/purchases/{purchase_id}")
def delete_purchase(purchase_id: int, user: str = User):
    with db.connect() as con:
        con.execute("DELETE FROM purchases WHERE id=?", (purchase_id,))
        db.audit(con, user, "delete purchase", str(purchase_id))
    return {"ok": True}
