"""Supplier-specific table layouts. Each takes pages of (words, width, height, text)."""
import re

from . import money
from .readers import _iso_date, _join, _lines, _number, empty_draft, empty_item


PUV_HEADER = ("CODE", "DESIGNATION", "QTE", "P.U.V", "REMISE", "P.U.V.TTC", "MONTANT", "TVA")
CODICE_HEADER = ("DESCRIZIONE", "UM", "QUANT", "PREZZO", "SC.%", "IMPORTO", "CONS")


def has_header(pages, *words) -> bool:
    return any(set(words) <= {w[4] for w in line} for line in _lines(pages[0][0]))


def _cells(line, bounds) -> dict:
    cells = {}
    for word in line:
        name = [n for n, left in bounds if word[0] >= left][-1]
        cells.setdefault(name, []).append(word)
    return {name: _join(words) for name, words in cells.items()}


def _score(line, bounds) -> float:
    """Lowest OCR confidence on a line (1.0 for text PDFs)."""
    return min((w[5] for w in line if len(w) == 6), default=1.0)


def _net_price(item) -> None:
    quantity, total = money.parse(item["quantity"]), money.parse(item["line_total"])
    if quantity and total is not None:
        item["unit_price"] = money.text(total / quantity)


# ---------- "CODE / DESIGNATION / QTE / P.U.V HT / REMISE / MONTANT HT" with stamp duty ----------
def puv_table(pages) -> tuple[dict, list[str]]:
    draft = empty_draft()
    for words, width, _, _ in pages:
        lines = _lines(words)
        header = next((l for l in lines if set(PUV_HEADER) <= {w[4] for w in l}), None)
        if header:
            x = {w[4]: w[0] for w in header}
            bounds = [("code", 0), ("description", x["CODE"] + 45), ("quantity", x["QTE"] - 10),
                      ("list_price", x["P.U.V"] - 8), ("discount", x["REMISE"] - 6), ("ttc", x["P.U.V.TTC"] - 6),
                      ("line_total", x["MONTANT"] - 4), ("vat_rate", x["TVA"] - 6)]
            item = None
            for line in lines:
                if line[0][1] <= header[0][1] + 3:
                    continue
                if line[0][4] in ("Base", "Cachet") or "TOTAL" in {w[4] for w in line}:
                    break
                cells = _cells(line, bounds)
                if "code" in cells and "quantity" in cells and "line_total" in cells:
                    item = empty_item()
                    item["reference"] = cells["code"]
                    item["description"] = cells.get("description", "")
                    for name in ("quantity", "list_price", "discount", "line_total", "vat_rate"):
                        item[name] = _number(cells.get(name, "").replace("%", ""))
                    item["confidence"] = _score(line, bounds)
                    _net_price(item)
                    draft["items"].append(item)
                elif item and set(cells) == {"description"}:
                    item["description"] += "\n" + cells["description"]
        for line in lines:
            joined = _join(line)
            for pattern, key in ((r"TOTAL HT ([\d ,.]+)$", "total_ht"), (r"Total TVA ([\d ,.]+)$", "total_vat"),
                                 (r"Timbre ([\d ,.]+)$", "stamp_duty"), (r"NET A PAYER ([\d ,.]+)$", "total_ttc")):
                match = re.search(pattern, joined)
                if match:
                    draft[key] = _number(match.group(1))

    first = _lines(pages[0][0])
    draft["supplier"] = _join(w for w in first[0] if w[0] < pages[0][1] / 2)
    for line in first:
        joined = _join(line)
        number = re.search(r"Numéro\s*:\s*([\w./-]+)", joined)
        if number:
            draft["number"] = number.group(1)
        dated = re.search(r"\bDate\s*:\s*(\d{2}/\d{2}/\d{4})", joined)
        if dated:
            draft["date"] = _iso_date(dated.group(1))
        tax = re.search(r"I\.F\s*:\s*(\S+)", _join(w for w in line if w[0] < pages[0][1] / 2))
        if tax and not draft["supplier_tax_id"]:
            draft["supplier_tax_id"] = tax.group(1)
    return draft, []


# ---------- Bilingual Italian / French "CODICE / DESCRIZIONE" offer ----------
UNITS = {"N": "pcs", "NR": "pcs", "PZ": "pcs"}


def codice_table(pages) -> tuple[dict, list[str]]:
    draft = empty_draft()
    draft["currency"] = "EUR"
    for words, _, _, _ in pages:
        lines = _lines(words)
        header = next((l for l in lines if set(CODICE_HEADER) <= {w[4] for w in l}), None)
        if not header:
            continue
        x = {w[4]: w[0] for w in header}
        bounds = [("code", 0), ("description", x["DESCRIZIONE"] - 6), ("unit", x["UM"] - 10),
                  ("quantity", x["QUANT"] - 22), ("list_price", x["PREZZO"] - 5), ("discount", x["SC.%"] - 10),
                  ("line_total", x["IMPORTO"] - 23), ("delivery", x["CONS"] - 3)]
        item, last_y = None, 0
        for line in lines:
            if line[0][1] <= header[0][1] + 12:
                continue
            if line[0][4] in ("NOTE", "CONDITIONS"):
                break
            cells = _cells(line, bounds)
            y = line[0][1]
            if "unit" in cells and _number(cells.get("quantity", "")) and _number(cells.get("line_total", "")):
                item = empty_item()
                code = cells.get("code", "")
                item["reference"] = code if any(c.isalnum() for c in code) else ""
                item["description"] = cells.get("description", "")
                item["unit"] = UNITS.get(cells["unit"].upper(), cells["unit"].lower())
                for name in ("quantity", "list_price", "discount", "line_total"):
                    item[name] = _number(cells.get(name, ""))
                item["vat_rate"] = "0.000"
                item["confidence"] = _score(line, bounds)
                _net_price(item)
                draft["items"].append(item)
                last_y = y
            elif item and set(cells) == {"description"} and y - last_y <= 14:
                item["description"] += "\n" + cells["description"]
                last_y = y
            elif "description" in cells:
                item = None  # a section title

    text = "\n".join(_join(line) for page in pages for line in _lines(page[0]))

    def find(pattern):
        match = re.search(pattern, text)
        return " ".join(match.group(1).split()) if match else ""

    top = _lines(pages[0][0])[0]
    draft["supplier"] = _join(w for w in top if w[0] > pages[0][1] * 0.4)
    draft["supplier_tax_id"] = find(r"P\.IVA\s*n\.\s*(\d+)")
    header_line = re.search(r"\b(\d+/\d{2,4})\s+(\d{2}/\d{2}/\d{4})", text)
    if header_line:
        draft["number"], draft["date"] = header_line.group(1), _iso_date(header_line.group(2))
    hours = find(r"VALIDITE\S*\s+DE\s+L.OFFRE\s*:\s*(\d+)\s*H")
    draft["validity_days"] = str(max(1, int(hours) // 24)) if hours else ""
    draft["payment_terms"] = find(r"CONDITIONS DE REGLEMENT\s+([^\n]+)")
    delivery = re.search(r"(DELAI DE LIVRAISON[\s\S]*?INCOTERMS[^\n]*)", text)
    draft["transport_terms"] = " ".join(delivery.group(1).split()) if delivery else ""
    total = find(r"€\s*([\d.]+,\d{2})\b")
    draft["total_ht"] = draft["total_ttc"] = _number(total)
    if total and re.search(r"Non imp", text):
        draft["total_vat"] = "0.000"
    return draft, []
