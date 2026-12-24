import hashlib
from datetime import date, datetime
from pathlib import Path

import pymupdf
from fastapi import Body, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import auth, db, money, readers, rules

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 20 * 1024 * 1024
TYPES = {".pdf": (b"%PDF", "application/pdf"), ".xlsx": (b"PK\x03\x04", "application/octet-stream"),
         ".png": (b"\x89PNG", "image/png"), ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
         ".jpeg": (b"\xff\xd8\xff", "image/jpeg")}

db.init()
db.backup()
app = FastAPI(title="IBB Quotation Intelligence", version="0.2.0", docs_url=None, redoc_url=None, openapi_url=None)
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
    ext = Path(name).suffix.lower()
    if ext not in TYPES:
        raise HTTPException(400, "Use PDF, XLSX, PNG or JPG. Save .xls and Word files as PDF or XLSX first.")
    content = file.file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(413, "File is larger than 20 MB")
    if not content.startswith(TYPES[ext][0]):
        raise HTTPException(400, f"This is not a real {ext} file")
    digest = hashlib.sha256(content).hexdigest()
    with db.connect() as con:
        saved = con.execute("""SELECT q.number FROM documents d JOIN quotations q ON q.document_id=d.id
                               WHERE d.sha256=?""", (digest,)).fetchone()
    if saved:
        raise HTTPException(409, f"This exact file is already saved as quotation {saved['number']}")
    try:
        if ext == ".pdf":
            draft, notes = readers.read_pdf(content)
        elif ext == ".xlsx":
            draft, notes = readers.read_xlsx(content)
        else:
            draft, notes = readers.empty_draft(), ["Image: there is no OCR yet, so enter the values by hand."]
    except Exception:
        raise HTTPException(400, "The file is damaged or password protected and cannot be read")
    (db.data_dir() / "documents" / f"{digest}{ext}").write_bytes(content)
    with db.connect() as con:
        con.execute("""INSERT OR IGNORE INTO documents(sha256,original_name,ext,uploaded_at,uploaded_by)
                       VALUES(?,?,?,?,?)""",
                    (digest, name, ext, datetime.now().isoformat(timespec="seconds"), user))
        document_id = con.execute("SELECT id FROM documents WHERE sha256=?", (digest,)).fetchone()[0]
        # Reuse the known supplier name when the tax number matches.
        if draft["supplier_tax_id"]:
            known = con.execute("SELECT name FROM suppliers WHERE tax_id=?", (draft["supplier_tax_id"],)).fetchone()
            if known:
                draft["supplier"] = known["name"]
    pages = 0
    if ext == ".pdf":
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            pages = min(pdf.page_count, 30)
    return {"document_id": document_id, "ext": ext, "pages": pages, "draft": draft, "notes": notes}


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
                        media_type=TYPES[row["ext"]][1], filename=row["original_name"],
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
        supplier = con.execute("SELECT id FROM suppliers WHERE name=?", (head["supplier"],)).fetchone()
        supplier_id = supplier["id"] if supplier else con.execute(
            "INSERT INTO suppliers(name,tax_id) VALUES(?,?)",
            (head["supplier"], head["supplier_tax_id"] or None)).lastrowid
        quote_id = con.execute(
            """INSERT INTO quotations(supplier_id,number,date,currency,validity_days,total_ht,total_vat,total_ttc,
               transport_terms,payment_terms,document_id,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (supplier_id, head["number"], head["date"], head["currency"], head["validity_days"],
             money.text(head["total_ht"]), money.text(head["total_vat"]), money.text(head["total_ttc"]),
             head["transport_terms"], head["payment_terms"], document_row["id"], user,
             datetime.now().isoformat(timespec="seconds"))).lastrowid
        for line_no, item in enumerate(head["items"], 1):
            key = rules.ref_key(item["reference"])
            product = con.execute("SELECT id FROM products WHERE ref_key=?", (key,)).fetchone() if key else None
            product_id = product["id"] if product else con.execute(
                "INSERT INTO products(ref_key,reference,name,brand) VALUES(?,?,?,?)",
                (key, item["reference"] or None, " ".join(item["description"].split()), item["brand"] or None)
            ).lastrowid
            con.execute(
                """INSERT INTO items(quotation_id,product_id,line_no,reference,description,brand,quantity,unit,
                   list_price,discount,unit_price,line_total,vat_rate,availability)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (quote_id, product_id, line_no, item["reference"], item["description"], item["brand"],
                 money.text(item["quantity"]), item["unit"], money.text(item["list_price"]),
                 money.text(item["discount"]), money.text(item["unit_price"]), money.text(item["line_total"]),
                 money.text(item["vat_rate"]), item["availability"]))
        db.audit(con, user, "save quotation", f"{head['supplier']} {head['number']}"
                 + (f"; accepted warnings: {' | '.join(warnings)}" if warnings else ""))
    return {"id": quote_id}


# ---------- reading ----------
@app.get("/api/quotations")
def quotations(user: str = User):
    with db.connect() as con:
        rows = con.execute("""SELECT q.*, s.name supplier, COUNT(i.id) lines FROM quotations q
            JOIN suppliers s ON s.id=q.supplier_id LEFT JOIN items i ON i.quotation_id=q.id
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
    expiring = [dict(q) | rules.expiry(q["date"], q["validity_days"]) for q in quotes]
    spend: dict = {}
    for p in purchases:
        total = spend.setdefault(p["currency"], [money.parse("0"), money.parse("0")])
        total[0] += money.parse(p["total"])
        total[1] += money.parse(p["below_quote"])
    return {"quotations": len(quotes), "suppliers": suppliers,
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
