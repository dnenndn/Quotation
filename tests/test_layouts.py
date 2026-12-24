"""Invented quotations in the two additional supplier layouts."""
import pymupdf

from app import readers


def pdf(rows, red=None) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    writer = pymupdf.TextWriter(page.rect)
    for x, y, text in rows:
        writer.append((x, y), text, font=pymupdf.Font("helv"), fontsize=7)  # supports the euro sign
    writer.write_text(page)
    for x, y, text in red or []:
        page.insert_text((x, y), text, fontsize=7, color=(1, 0, 0))
    return doc.tobytes()


PUV = [(18, 30, "TEST SUPPLY"), (18, 90, "I.F : 7777777/A/M/000"), (130, 160, "Numéro : 555"),
       (130, 180, "Date : 04/02/2030"), (41, 310, "CODE"), (172, 310, "DESIGNATION"), (318, 310, "QTE"),
       (356, 310, "P.U.V HT"), (409, 310, "REMISE"), (451, 310, "P.U.V.TTC"), (498, 310, "MONTANT HT"),
       (557, 310, "TVA"), (17, 328, "AB-1"), (90, 328, "Test relay"), (339, 328, "2"), (367, 328, "1 000,000"),
       (426, 328, "25%"), (462, 328, "892,500"), (509, 328, "1 500,000"), (557, 328, "19%"),
       (90, 337, "second line of text"), (38, 580, "Base"), (428, 600, "TOTAL HT"), (540, 600, "1 500,000"),
       (428, 650, "Total TVA"), (540, 650, "285,000"), (428, 680, "Timbre"), (550, 680, "1,000"),
       (428, 696, "NET A PAYER"), (540, 696, "1 786,000")]

CODICE = [(290, 25, "TEST MACHINES SPA"), (290, 40, "P.IVA n. 0123456789"), (150, 190, "12/30"),
          (245, 190, "05/02/2030"), (35, 245, "CODICE ART."), (110, 245, "DESCRIZIONE"), (315, 245, "UM"),
          (367, 245, "QUANT"), (400, 245, "PREZZO UNITARIO"), (470, 245, "SC.%"), (503, 245, "IMPORTO"),
          (545, 245, "CONS"), (109, 270, "POUR A SECTION"), (35, 295, "P-9"), (109, 295, "Test pulley"),
          (316, 295, "N"), (364, 295, "4,000"), (406, 295, "1.000,000"), (461, 295, "15,00"),
          (496, 295, "3.400,00"), (109, 305, "POIDS NET: 1 KG"), (109, 340, "POUR ANOTHER SECTION"),
          (35, 600, "NOTE"), (60, 640, "N10 - Non imp. Art 8"), (500, 640, "€3.400,00")]


def test_puv_layout_with_stamp_duty():
    draft, _, _ = readers.read_pdf(pdf(PUV))
    assert (draft["supplier"], draft["number"], draft["date"]) == ("TEST SUPPLY", "555", "2030-02-04")
    assert (draft["total_ht"], draft["stamp_duty"], draft["total_ttc"]) == ("1500.000", "1.000", "1786.000")
    (item,) = draft["items"]
    assert (item["reference"], item["quantity"], item["unit_price"]) == ("AB-1", "2.000", "750.000")
    assert item["description"] == "Test relay\nsecond line of text"


def test_codice_layout():
    draft, _, _ = readers.read_pdf(pdf(CODICE))
    assert (draft["supplier"], draft["number"], draft["currency"]) == ("TEST MACHINES SPA", "12/30", "EUR")
    assert (draft["total_ttc"], draft["total_vat"]) == ("3400.000", "0.000")
    (item,) = draft["items"]
    assert (item["reference"], item["unit"], item["unit_price"]) == ("P-9", "pcs", "850.000")
    assert "SECTION" not in item["description"]
    assert "marked_up" not in draft


def test_red_corrections_are_ignored_and_flagged():
    draft, notes, _ = readers.read_pdf(pdf(CODICE, red=[(345, 295, "3")]))
    assert draft["items"][0]["quantity"] == "4.000"
    assert draft["marked_up"] and any("corrections" in n for n in notes)


def test_clean_layouts_save_automatically():
    from app import db, ingest
    db.db_path().unlink(missing_ok=True)
    db.init()
    for content in (pdf(PUV), pdf(CODICE)):
        result = ingest.ingest(content, "q.pdf", "t")
        assert result["status"] == "saved", result
    assert ingest.ingest(pdf(CODICE, red=[(345, 295, "3")]), "m.pdf", "t")["status"] == "review"
