"""The model is faked: these test what the app does with its answers."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymupdf
import pytest

from app import ai, db, ingest

ANSWER = {"supplier": "NEW VENDOR", "number": "Q-77", "date": "03/04/2030", "currency": "tnd",
          "total_ht": "1 250,500", "total_ttc": "1 250,500",
          "items": [{"reference": "NV-1", "description": "Gear", "quantity": "2", "unit_price": "625,250",
                     "line_total": "1 250,500"},
                    {"reference": "INVENTED-9", "description": "Ghost", "quantity": "2", "unit_price": "999,999"}]}


def document() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    for y, text in ((50, "NEW VENDOR"), (70, "Offer Q-77 of 03/04/2030"), (100, "NV-1 Gear 2 625,250 1 250,500"),
                    (130, "Total 1 250,500")):
        page.insert_text((50, y), text)
    return doc.tobytes()


class FakeOllama(BaseHTTPRequestHandler):
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"models": [{"name": ai.MODEL}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert request["format"]["type"] == "object" and "NV-1" in request["messages"][0]["content"]
        self.reply({"message": {"content": json.dumps(ANSWER)}})

    def log_message(self, *args):
        pass


@pytest.fixture()
def fresh():
    db.db_path().unlink(missing_ok=True)
    db.init()


def row():
    with db.connect() as con:
        return dict(con.execute("SELECT * FROM documents").fetchone())


def test_waits_while_ollama_is_off(fresh, monkeypatch):
    monkeypatch.setattr(ai, "URL", "http://127.0.0.1:1")
    assert ingest.ingest(document(), "new.pdf", "t")["status"] == "review"
    assert not ingest.read_next_with_ai() and row()["ai"] == "pending"


def test_reads_checks_and_never_saves(fresh, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(ai, "URL", f"http://127.0.0.1:{server.server_port}")
    ingest.ingest(document(), "new.pdf", "t")
    assert ingest.read_next_with_ai()
    server.shutdown()
    stored = row()
    draft = json.loads(stored["draft"])["draft"]
    assert stored["ai"] == "done" and "removed" in stored["message"]
    assert (draft["supplier"], draft["date"], draft["total_ttc"]) == ("NEW VENDOR", "2030-04-03", "1250.500")
    assert draft["items"][0]["unit_price"] == "625.250"
    assert draft["items"][1]["reference"] == "" and draft["items"][1]["unit_price"] == ""
    with db.connect() as con:
        assert not con.execute("SELECT 1 FROM quotations").fetchone()


def test_too_slow_document_fails_instead_of_blocking(fresh, monkeypatch):
    def slow(*args, **kwargs):
        raise TimeoutError

    ingest.ingest(document(), "new.pdf", "t")
    monkeypatch.setattr(ai, "status", lambda: {"running": True, "installed": True, "model": ai.MODEL})
    monkeypatch.setattr(ai, "_request", slow)
    assert ingest.read_next_with_ai()
    assert row()["ai"] == "failed" and "minutes" in row()["message"]


def test_stopped_reading_is_not_applied(fresh, monkeypatch):
    ingest.ingest(document(), "new.pdf", "t")
    monkeypatch.setattr(ai, "status", lambda: {"running": True, "installed": True, "model": ai.MODEL})

    def stopped_meanwhile(text):
        with db.connect() as con:
            con.execute("UPDATE documents SET ai=NULL")
        return ANSWER

    monkeypatch.setattr(ai, "chat", stopped_meanwhile)
    before = row()["draft"]
    assert ingest.read_next_with_ai()
    assert row()["draft"] == before and row()["ai"] is None
