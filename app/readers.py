"""Turn a document into a DRAFT quotation. Nothing here is saved: a person reviews it first."""
import io
import re
import unicodedata
from datetime import datetime

import pymupdf
import openpyxl

from . import money, ocr


def empty_draft() -> dict:
    return {"supplier": "", "supplier_tax_id": "", "number": "", "date": "", "currency": "TND",
            "validity_days": "", "total_ht": "", "total_vat": "", "stamp_duty": "", "total_ttc": "",
            "transport_terms": "", "payment_terms": "", "items": []}


def empty_item() -> dict:
    return {"reference": "", "brand": "", "description": "", "quantity": "1", "unit": "pcs", "list_price": "",
            "discount": "", "unit_price": "", "line_total": "", "vat_rate": "", "availability": ""}


def _number(text: str) -> str:
    try:
        return money.text(money.parse(text)) or ""
    except ValueError:
        return ""


def _iso_date(text: str) -> str:
    try:
        return datetime.strptime(text, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return ""


def _lines(words, tolerance=3):
    """Group PyMuPDF words into visual lines, top to bottom."""
    lines = []
    for word in sorted(words, key=lambda w: (w[1], w[0])):
        if lines and abs(word[1] - lines[-1][0][1]) <= tolerance:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w[0]) for line in lines]


def _join(words) -> str:
    return " ".join(w[4] for w in words)


def _plain(word: str) -> str:
    """Lower case without accents: OCR often drops them."""
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if not unicodedata.combining(c))


def _column_table(words, height):
    """Read the 'Désignation / Qté / P.U. HT / % REM / ...' table by column position."""
    lines = _lines(words)
    header = next((l for l in lines if {"designation", "qte"} <= {_plain(w[4]) for w in l}), None)
    if not header:
        return []
    starts = {}
    amounts = []
    names = {"qte": "Qté", "p.u.": "P.U.", "%": "%", "tva": "TVA", "disponibilite": "DISPONIBILITE"}
    for x, word in ((w[0], w[4]) for w in header):
        if _plain(word) in names:
            starts[names[_plain(word)]] = x
        elif word.startswith("P.U.A"):
            starts["net"] = x
        elif word == "Montant":
            amounts.append(x)
    if len(amounts) != 2 or not {"Qté", "P.U.", "%", "net", "TVA", "DISPONIBILITE"} <= set(starts):
        return []
    bounds = [("designation", 0), ("quantity", starts["Qté"] - 8), ("list_price", starts["P.U."] - 8),
              ("discount", starts["%"] - 6), ("unit_price", starts["net"] - 6), ("line_total", amounts[0] - 6),
              ("vat_rate", starts["TVA"] - 6), ("ttc", amounts[1] - 6), ("availability", starts["DISPONIBILITE"] - 6)]

    def column(word):
        return [name for name, left in bounds if word[0] >= left][-1]

    top = header[0][1]
    footer = next((l[0][1] for l in lines if l[0][1] > top and l[0][4] == "Code"), height)
    body = [w for l in lines for w in l if top + 8 < w[1] < footer - 4]
    anchors = sorted(w[1] for w in body if w[0] < 20 and w[4].isdigit())
    items = []
    for index, anchor in enumerate(anchors):
        end = anchors[index + 1] - 6 if index + 1 < len(anchors) else footer - 4
        cells = {name: [] for name, _ in bounds}
        scores = []
        for line in _lines([w for w in body if anchor - 6 <= w[1] < end]):
            parts = {}
            for word in line:
                if not (word[0] < 20 and word[4].isdigit()):
                    parts.setdefault(column(word), []).append(word)
            for name, found in parts.items():
                # Lowest OCR confidence of the values that arithmetic cannot verify or that feed it.
                if len(found[0]) == 6 and (name in ("quantity", "line_total") or
                                           (name == "designation" and not cells[name])):
                    scores.extend(w[5] for w in found)
                cells[name].append(_join(found))
        item = empty_item()
        item["confidence"] = min(scores, default=1.0)
        designation = cells["designation"]
        if designation:
            # Keep the supplier's own wording, line by line.
            item["description"] = "\n".join(designation)
            first = designation[0]
            if " " not in first and any(c.isdigit() for c in first):
                item["reference"] = first
                if len(designation) > 1 and re.fullmatch(r"[A-Za-z][A-Za-z&.-]+", designation[1]):
                    item["brand"] = designation[1]
        for name in ("quantity", "list_price", "discount", "unit_price", "line_total", "vat_rate"):
            item[name] = _number(" ".join(cells[name]))
        item["availability"] = " ".join(cells["availability"])
        # Some PDFs cut long net prices ('1 202,...'): derive it from the line amount.
        if not item["unit_price"] and item["line_total"] and item["quantity"]:
            quantity = money.parse(item["quantity"])
            if quantity:
                item["unit_price"] = money.text(money.parse(item["line_total"]) / quantity)
        items.append(item)
    return items


def _parse(pages) -> tuple[dict, list[str]]:
    """pages: list of (words, width, height, text)."""
    from . import layouts
    if layouts.has_header(pages, *layouts.PUV_HEADER):
        return layouts.puv_table(pages)
    if layouts.has_header(pages, *layouts.CODICE_HEADER):
        return layouts.codice_table(pages)
    draft = empty_draft()
    text = "\n".join(page[3] for page in pages)
    for words, width, height, _ in pages:
        draft["items"].extend(_column_table(words, height))
    words, width = pages[0][0], pages[0][1]
    for line in _lines(words):
        joined = _join(line)
        for label, key in (("Total HT", "total_ht"), ("Total TVA", "total_vat"), ("Total TTC", "total_ttc")):
            if label in joined:
                start = next((i for i in range(len(line) - 1)
                              if f"{line[i][4]} {line[i + 1][4]}" == label), None)
                if start is not None:
                    draft[key] = _number(_join(line[start + 2:]))
        # The supplier's tax number is in the right-hand header; the customer's is on the left.
        right = _join(w for w in line if w[0] > width / 2)
        tax = re.search(r"M\.F\s*:\s*(\S+)", right)
        if tax and not draft["supplier_tax_id"]:
            draft["supplier_tax_id"] = tax.group(1)

    def find(pattern):
        match = re.search(pattern, text)
        return " ".join(match.group(1).split()) if match else ""

    draft["number"] = find(r"N°\s*([\w./-]*\d[\w./-]*)")
    draft["date"] = _iso_date(find(r"le\s+(\d{2}/\d{2}/\d{4})"))
    draft["validity_days"] = find(r"(\d+)\s*Jours")
    draft["supplier"] = find(r"la société\s+([A-Z0-9][A-Z0-9 &'.-]+?)\s+et\s")
    pickup = re.search(r"(Enlèvement[^\n]*)(?:\n\s*(Ou [^\n]*))?", text)
    if pickup:
        draft["transport_terms"] = " ".join(part.strip() for part in pickup.groups() if part)
    notes = [] if draft["items"] else ["The line table of this layout is not recognised: add the lines by hand."]
    return draft, notes


def _is_red(colour: int) -> bool:
    return (colour >> 16) > 170 and (colour >> 8 & 255) < 90 and (colour & 255) < 90


def _printed_words(page):
    """Return (words without red corrections, whether the page carries hand markup)."""
    red = [pymupdf.Rect(span["bbox"]) for block in page.get_text("dict")["blocks"]
           for line in block.get("lines", []) for span in line["spans"]
           if _is_red(span["color"]) and any(c.isdigit() for c in span["text"])]
    words = page.get_text("words")
    kept = [w for w in words
            if not any(pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) in r for r in red)]
    crossed = any(a.type[1] in ("Line", "StrikeOut", "Ink", "FreeText", "Redact") for a in page.annots())
    return kept, crossed or len(kept) < len(words)


def _ocr_page(image: bytes, scale: float, width: float, height: float):
    words = ocr.read_image(image, scale)
    return words, width, height, "\n".join(_join(line) for line in _lines(words))


def read_pdf(content: bytes) -> tuple[dict, list[str], bool]:
    """Return (draft, notes, used_ocr)."""
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        if doc.page_count > 100:
            return empty_draft(), ["This PDF has more than 100 pages. Enter the values by hand."], False
        pages, scanned, marked = [], False, False
        for number, page in enumerate(doc):
            text = page.get_text()
            if len(text.strip()) >= 30:
                words, markup = _printed_words(page)
                marked = marked or markup
                pages.append((words, page.rect.width, page.rect.height, text))
            elif number < 8 and ocr.available():
                scanned = True
                dpi = min(250, int(3000 * 72 / max(page.rect.width, page.rect.height)))
                pages.append(_ocr_page(page.get_pixmap(dpi=dpi).tobytes("png"), 72 / dpi,
                                       page.rect.width, page.rect.height))
    if not pages:
        return empty_draft(), ["This is a scan and the OCR component is not installed."], False
    draft, notes = _parse(pages)
    if marked:
        draft["marked_up"] = True
        notes.append("This file has corrections or crossed-out values. The supplier's printed figures were read; "
                     "check whether you agreed different ones")
    return draft, notes, scanned


def read_image(content: bytes) -> tuple[dict, list[str], bool]:
    if not ocr.available():
        return empty_draft(), ["The OCR component is not installed: enter the values by hand."], False
    picture = pymupdf.Pixmap(content)
    if picture.width * picture.height > 40_000_000:
        return empty_draft(), ["This image is too large to read. Enter the values by hand."], False
    # Treat the photo as a page of A4 width.
    scale = 612 / picture.width
    draft, notes = _parse([_ocr_page(content, scale, 612, picture.height * scale)])
    return draft, notes, True


def _spaced(words) -> str:
    """Lines of text with | between columns, which helps a model keep values apart."""
    rows = []
    for line in _lines(words):
        row, right = "", None
        for word in line:
            row += word[4] if right is None else (" | " if word[0] - right > 10 else " ") + word[4]
            right = word[2]
        rows.append(row)
    return "\n".join(rows)


def page_texts(content: bytes, ext: str) -> list[str]:
    """The document's text, page by page, for AI reading."""
    if ext == ".xlsx":
        book = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        rows = [" | ".join(str(v) for v in row if v is not None)
                for row in book.active.iter_rows(max_row=500, max_col=40, values_only=True)]
        book.close()
        return ["\n".join(r for r in rows if r)]
    if ext != ".pdf":
        if not ocr.available():
            return []
        picture = pymupdf.Pixmap(content)
        if picture.width * picture.height > 40_000_000:
            return []
        return [_spaced(ocr.read_image(content, 612 / picture.width))]
    pages = []
    with pymupdf.open(stream=content, filetype="pdf") as doc:
        for number, page in enumerate(doc):
            if number >= 12:
                break
            if len(page.get_text().strip()) >= 30:
                pages.append(_spaced(_printed_words(page)[0]))
            elif number < 8 and ocr.available():
                dpi = min(250, int(3000 * 72 / max(page.rect.width, page.rect.height)))
                pages.append(_spaced(ocr.read_image(page.get_pixmap(dpi=dpi).tobytes("png"), 72 / dpi)))
    return pages


HEADINGS = {
    "reference": ("reference", "référence", "ref", "réf", "code article", "part number"),
    "description": ("description", "désignation", "designation", "article", "libellé"),
    "brand": ("brand", "marque"),
    "quantity": ("qty", "quantity", "qté", "qte", "quantité"),
    "unit": ("unit", "unité", "uom"),
    "list_price": ("list price", "prix catalogue"),
    "discount": ("discount", "remise", "% rem"),
    "unit_price": ("unit price", "p.u. ht", "pu ht", "prix unitaire", "p.u.", "prix unitaire ht", "net price"),
    "line_total": ("total ht", "montant ht", "total", "montant", "amount"),
    "vat_rate": ("tva", "vat"),
    "availability": ("availability", "disponibilité", "disponibilite", "délai", "delai"),
}


def read_xlsx(content: bytes) -> tuple[dict, list[str]]:
    draft = empty_draft()
    book = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    columns = {}
    for row in book.active.iter_rows(max_row=2000, max_col=60, values_only=True):
        cells = ["" if v is None else str(v).strip() for v in row]
        if not columns:
            found = {}
            for index, cell in enumerate(cells):
                for key, names in HEADINGS.items():
                    if cell.lower().rstrip(" :") in names and key not in found:
                        found[key] = index
            if {"description", "quantity", "unit_price"} <= set(found):
                columns = found
            continue
        item = empty_item()
        for key, index in columns.items():
            value = row[index] if index < len(row) else None
            if value is None:
                continue
            if key in ("quantity", "list_price", "discount", "unit_price", "line_total", "vat_rate"):
                item[key] = _number(str(value))
            else:
                item[key] = str(value).strip()
        if item["description"] and item["unit_price"]:
            draft["items"].append(item)
    book.close()
    note = "Excel: check every value and type the supplier, number, date and totals."
    if not columns:
        note = "No header row with description, quantity and unit price was found: add the lines by hand."
    return draft, [note]
