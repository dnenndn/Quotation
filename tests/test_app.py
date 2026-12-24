"""All names, references and prices here are invented."""
import io

import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import auth, db, ingest, money, ocr
from app.main import app

HEADERS = {"X-IBB": "1"}


@pytest.fixture()
def client():
    db.db_path().unlink(missing_ok=True)
    db.init()
    auth.sessions.clear()
    auth.failures.clear()
    c = TestClient(app, client=("127.0.0.1", 5000), headers=HEADERS)
    assert c.post("/api/setup", json={"name": "tester", "password": "password123"}).status_code == 200
    return c


def make_pdf(number="2030/0001") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)

    def put(x, y, text):
        page.insert_text((x, y), text, fontsize=7)

    put(420, 30, "M.F :9999999X/A/M/000")
    put(420, 60, "le 05/03/2030")
    put(250, 80, f"N°{number}")
    for x, label in ((2, "Item"), (60, "Désignation"), (165, "Qté"), (209, "P.U. HT"), (254, "% REM"),
                     (287, "P.U.A.Remise"), (334, "Montant HT"), (396, "TVA"), (424, "Montant TTC"),
                     (483, "DISPONIBILITE")):
        put(x, 278, label)
    for x, text in ((4, "1"), (172, "1,000"), (207, "1 500,000"), (263, "20"), (289, "1 200,..."),
                    (344, "1 200,000"), (400, "19"), (426, "1 428,000"), (485, "En stock")):
        put(x, 298, text)
    put(28, 296, "ABC-100")
    put(28, 308, "Acme")
    put(28, 320, "Controller unit")
    put(11, 608, "Code")
    put(337, 620, "Total HT")
    put(520, 620, "1 200,000")
    put(337, 632, "Total TVA")
    put(520, 632, "228,000")
    put(337, 644, "Total TTC")
    put(520, 644, "1 428,000")
    put(20, 700, "Validité de l'offre 15 Jours")
    put(20, 712, "la société TEST TRADING et de son client")
    return doc.tobytes()


def upload(client, content, name="q.pdf"):
    return client.post("/api/documents", files={"file": (name, content)})


def plain_pdf(marker) -> bytes:
    """A layout the reader does not know, so it waits for review."""
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), f"Some other supplier layout, reference {marker}")
    return doc.tobytes()


def review_of(client, content):
    result = upload(client, content).json()
    return result, client.get(f"/api/documents/{result['document_id']}/review").json()


def save(client, number="2030/0001", supplier="TEST TRADING", price="100", ref="ABC-100", currency="TND",
         date="2030-01-01", unit="pcs"):
    document = upload(client, plain_pdf(f"{supplier}-{number}-{price}-{date}")).json()["document_id"]
    draft = {"supplier": supplier, "number": number, "date": date, "currency": currency, "validity_days": "15",
             "total_ht": price, "total_ttc": price,
             "items": [{"reference": ref, "description": f"Part {ref}", "quantity": "1", "unit": unit,
                        "unit_price": price}]}
    return client.post("/api/quotations", json={"document_id": document, "draft": draft, "accept_warnings": True})


@pytest.mark.parametrize("text,expected", [("1 503,000", "1503.000"), ("1,503.00", "1503.000"),
                                           ("1.503,5", "1503.500"), ("67,0225", "67.023"), ("", None)])
def test_amounts(text, expected):
    assert money.text(money.parse(text)) == expected


def test_reads_pdf_including_cut_off_price(client):
    draft = review_of(client, make_pdf())[1]["draft"]
    assert (draft["supplier"], draft["number"], draft["date"]) == ("TEST TRADING", "2030/0001", "2030-03-05")
    assert draft["total_ttc"] == "1428.000"
    item = draft["items"][0]
    assert (item["reference"], item["brand"], item["unit_price"]) == ("ABC-100", "Acme", "1200.000")
    assert item["description"] == "ABC-100\nAcme\nController unit"


def test_page_preview(client):
    result, data = review_of(client, make_pdf())
    assert data["pages"] == 1
    image = client.get(f"/api/documents/{result['document_id']}/pages/1")
    assert image.content.startswith(b"\x89PNG")
    assert client.get(f"/api/documents/{result['document_id']}/pages/2").status_code == 404


def test_reads_excel(client):
    book = openpyxl.Workbook()
    book.active.append(["Référence", "Désignation", "Qté", "P.U. HT"])
    book.active.append(["X1", "Valve", 2, 10.5])
    buffer = io.BytesIO()
    book.save(buffer)
    result = upload(client, buffer.getvalue(), "q.xlsx").json()
    assert result["status"] == "review"
    items = client.get(f"/api/documents/{result['document_id']}/review").json()["draft"]["items"]
    assert items[0]["unit_price"] == "10.500" and items[0]["quantity"] == "2.000"


def test_rejects_wrong_files(client):
    assert upload(client, b"junk", "q.xlsx").status_code == 400
    assert upload(client, b"%PDF-broken", "q.pdf").status_code == 400
    assert upload(client, b"x", "q.docx").status_code == 400


def test_clean_pdf_saves_itself_once(client):
    content = make_pdf()
    result = upload(client, content).json()
    assert result["status"] == "saved"
    assert client.get("/api/quotations").json()[0]["auto"] == 1
    assert upload(client, content).json()["status"] == "duplicate"
    assert len(client.get("/api/quotations").json()) == 1


def test_doubtful_document_waits_and_needs_confirmation(client):
    result, data = review_of(client, plain_pdf("x"))
    assert result["status"] == "review" and len(client.get("/api/documents").json()["waiting"]) == 1
    draft = data["draft"] | {"supplier": "A", "number": "1", "date": "2030-01-01", "total_ht": "999",
                             "total_ttc": "999", "items": [{"description": "d", "quantity": "1", "unit_price": "5"}]}
    body = {"document_id": result["document_id"], "draft": draft}
    refused = client.post("/api/quotations", json=body)
    assert refused.status_code == 422 and refused.json()["warnings"]
    assert client.post("/api/quotations", json=body | {"accept_warnings": True}).status_code == 200
    assert client.get("/api/documents").json()["waiting"] == []
    assert any("already saved" in e for e in client.post("/api/check", json=draft).json()["errors"])


def test_pdf_with_bytes_before_header_is_accepted(client):
    result = upload(client, b"\xef\xbb\xbf\r\n" + make_pdf("2030/0042"))
    assert result.status_code == 200 and result.json()["status"] == "saved", result.json()


def test_watched_folder(client):
    root = ingest.inbox()
    (root / "good.pdf").write_bytes(make_pdf("2030/0007"))
    (root / "other.pdf").write_bytes(plain_pdf("y"))
    (root / "bad.pdf").write_bytes(b"junk")
    ingest.scan_inbox(settle_seconds=0)
    assert (root / "done" / "good.pdf").exists()
    assert (root / "review" / "other.pdf").exists()
    assert (root / "failed" / "bad.pdf").exists()
    assert len(client.get("/api/quotations").json()) == 1


@pytest.mark.skipif(not ocr.available(), reason="OCR not installed")
def test_scanned_pdf_is_read(client):
    with pymupdf.open(stream=make_pdf("2030/0009"), filetype="pdf") as source:
        picture = source[0].get_pixmap(dpi=250)
    scan = pymupdf.open()
    page = scan.new_page(width=612, height=792)
    page.insert_image(page.rect, pixmap=picture)
    result = upload(client, scan.tobytes(deflate=True)).json()
    draft = client.get(f"/api/documents/{result['document_id']}/review").json()["draft"]
    assert draft["items"], result
    assert (draft["items"][0]["reference"], draft["items"][0]["unit_price"]) == ("ABC-100", "1200.000")


def test_price_change_only_within_same_supplier_currency_and_unit(client):
    save(client, "1", price="100", date="2030-01-01")
    save(client, "2", price="40", currency="EUR", date="2030-02-01")
    save(client, "3", price="90", supplier="OTHER CO", date="2030-03-01")
    save(client, "4", price="110", date="2030-04-01")
    (block,) = client.get("/api/comparison").json()
    assert [o["change_percent"] for o in block["offers"]] == [None, None, None, "10.00"]
    (saving,) = block["savings"]
    assert (saving["currency"], saving["per_unit"]) == ("TND", "20.000")


def test_equivalents_are_manual_and_reversible(client):
    save(client, "1", price="100", ref="A")
    save(client, "2", price="60", ref="B")
    blocks = client.get("/api/comparison").json()
    assert len(blocks) == 2 and not any(b["savings"] for b in blocks)
    ids = [b["products"][0]["id"] for b in blocks]
    client.post("/api/equivalents", json={"product_ids": ids, "note": "checked"})
    (block,) = client.get("/api/comparison").json()
    assert block["savings"][0]["per_unit"] == "40.000" and block["approved_by"] == "tester"
    client.delete(f"/api/equivalents/{ids[0]}")
    assert len(client.get("/api/comparison").json()) == 2


def test_purchases(client):
    quote = save(client, price="100").json()["id"]
    item = client.get(f"/api/quotations/{quote}").json()["items"][0]["id"]
    body = {"item_id": item, "ordered_on": "2030-01-10", "quantity": "2", "unit_price": "95"}
    assert client.post("/api/purchases", json=body).status_code == 200
    assert client.get("/api/dashboard").json()["spend"] == [
        {"currency": "TND", "total": "190.000", "below_quote": "10.000"}]
    assert client.delete(f"/api/quotations/{quote}").status_code == 409


def test_access_control(client):
    stranger = TestClient(app, client=("192.168.1.20", 5000), headers=HEADERS)
    assert stranger.get("/api/quotations").status_code == 401
    assert stranger.get("/api/documents/1").status_code == 401
    assert stranger.post("/api/setup", json={"name": "x", "password": "password123"}).status_code == 403
    assert client.post("/api/logout", headers={"X-IBB": ""}).status_code == 403
    for _ in range(5):
        stranger.post("/api/login", json={"name": "tester", "password": "wrong"})
    assert stranger.post("/api/login", json={"name": "tester", "password": "password123"}).status_code == 429


def test_watched_user_folder_reads_new_files_and_leaves_them(client, tmp_path):
    (tmp_path / "2030").mkdir()
    good = tmp_path / "2030" / "good.pdf"
    good.write_bytes(make_pdf("2030/0100"))
    (tmp_path / "bad.pdf").write_bytes(b"junk")
    (tmp_path / "notes.txt").write_text("ignored")
    assert client.put("/api/watch", json={"folder": f'"{tmp_path}"'}).status_code == 200
    ingest.scan_watched(settle_seconds=0)
    ingest.scan_watched(settle_seconds=0)  # nothing new: nothing repeats
    assert good.exists() and len(client.get("/api/quotations").json()) == 1
    status = client.get("/api/watch").json()
    assert status["processed"] == 2 and len(status["failed"]) == 1
    (tmp_path / "later.pdf").write_bytes(make_pdf("2030/0101"))
    ingest.scan_watched(settle_seconds=0)
    assert len(client.get("/api/quotations").json()) == 2


def test_watched_folder_setting_is_restricted(client, tmp_path):
    assert client.put("/api/watch", json={"folder": str(tmp_path / "missing")}).status_code == 400
    assert client.put("/api/watch", json={"folder": str(db.data_dir())}).status_code == 400
    other = TestClient(app, client=("192.168.1.9", 5), headers=HEADERS)
    other.post("/api/login", json={"name": "tester", "password": "password123"})
    assert other.put("/api/watch", json={"folder": str(tmp_path)}).status_code == 403
