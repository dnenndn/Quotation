"""Checks before saving, and price comparison."""
from datetime import date, timedelta
from decimal import Decimal

from . import money


def ref_key(reference: str | None) -> str | None:
    return "".join((reference or "").split()).upper() or None


def _value(source: dict, key: str, label: str, errors: list):
    try:
        number = money.parse(source.get(key))
    except ValueError as error:
        errors.append(f"{label}: {error}")
        return None
    if number is not None and number < 0:
        errors.append(f"{label} cannot be negative")
    return number


def check(con, draft: dict) -> tuple[dict, list[str], list[str]]:
    """Return (clean values, errors that block saving, warnings the user must accept)."""
    errors, warnings = [], []
    head = {k: str(draft.get(k) or "").strip() for k in
            ("supplier", "supplier_tax_id", "number", "date", "currency", "transport_terms", "payment_terms")}
    head["currency"] = head["currency"].upper()
    for key, label in (("supplier", "Supplier"), ("number", "Quotation number")):
        if not head[key]:
            errors.append(f"{label} is required")
    try:
        head["date"] = date.fromisoformat(head["date"]).isoformat()
    except ValueError:
        errors.append("Quotation date is required")
    if len(head["currency"]) != 3 or not head["currency"].isalpha():
        errors.append("Currency must be a 3-letter code such as TND or EUR")
    validity = str(draft.get("validity_days") or "").strip()
    if validity and not (validity.isdigit() and int(validity) <= 3650):
        errors.append("Validity must be a number of days")
    head["validity_days"] = int(validity) if validity.isdigit() and int(validity) <= 3650 else None
    for key, label in (("total_ht", "Total HT"), ("total_vat", "Total VAT"), ("total_ttc", "Total TTC"),
                       ("stamp_duty", "Stamp duty")):
        head[key] = _value(draft, key, label, errors)

    items = []
    raw_items = draft.get("items") if isinstance(draft.get("items"), list) else []
    if not raw_items:
        errors.append("Add at least one line")
    for number, raw in enumerate(raw_items, 1):
        where = f"Line {number}"
        raw = raw if isinstance(raw, dict) else {}
        item = {k: str(raw.get(k) or "").strip() for k in
                ("reference", "brand", "description", "unit", "availability")}
        item["unit"] = item["unit"].lower() or "pcs"
        for key in ("quantity", "list_price", "discount", "unit_price", "line_total", "vat_rate"):
            item[key] = _value(raw, key, f"{where} {key.replace('_', ' ')}", errors)
        if not item["description"]:
            errors.append(f"{where}: description is required")
        if not item["quantity"]:
            errors.append(f"{where}: quantity must be more than zero")
        if item["unit_price"] is None:
            errors.append(f"{where}: net unit price is required")
        elif item["quantity"]:
            expected = money.q3(item["quantity"] * item["unit_price"])
            # Documents print rounded unit prices and line amounts.
            tolerance = Decimal("0.005") + item["quantity"] * money.STEP / 2
            if item["line_total"] is None:
                item["line_total"] = expected
            elif abs(expected - item["line_total"]) > tolerance:
                warnings.append(f"{where}: quantity × price is {expected}, document says {item['line_total']}")
            if item["list_price"] is not None and item["discount"] is not None:
                net = money.q3(item["list_price"] * (100 - item["discount"]) / 100)
                if abs(net - item["unit_price"]) > Decimal("0.005"):
                    warnings.append(f"{where}: list price less discount is {net}, net price is {item['unit_price']}")
        items.append(item)

    if not errors:
        lines = sum((i["line_total"] for i in items), Decimal(0))
        ht, vat, ttc = head["total_ht"], head["total_vat"], head["total_ttc"]
        if ht is None or ttc is None:
            warnings.append("Totals are missing, so they cannot be checked")
        if ht is not None and abs(lines - ht) > Decimal("0.005"):
            warnings.append(f"Lines add up to {money.q3(lines)}, total HT says {ht}")
        if vat is not None and all(i["vat_rate"] is not None for i in items):
            expected = money.q3(sum((i["line_total"] * i["vat_rate"] / 100 for i in items), Decimal(0)))
            if abs(expected - vat) > Decimal("0.005"):
                warnings.append(f"VAT on the lines is {expected}, total VAT says {vat}")
        stamp = head["stamp_duty"] or Decimal(0)
        if None not in (ht, vat, ttc) and abs(ht + vat + stamp - ttc) > Decimal("0.005"):
            warnings.append(f"HT + VAT + stamp is {money.q3(ht + vat + stamp)}, total TTC says {ttc} (transport?)")
        same = con.execute("""SELECT 1 FROM quotations q JOIN suppliers s ON s.id=q.supplier_id
                              WHERE s.name=? AND q.number=?""", (head["supplier"], head["number"])).fetchone()
        if same:
            errors.append(f"Quotation {head['number']} from {head['supplier']} is already saved")
    head["items"] = items
    return head, errors, warnings


def expiry(quote_date: str, validity_days: int | None, today: date | None = None) -> dict:
    if validity_days is None:
        return {"expires_on": None, "status": "unknown"}
    end = date.fromisoformat(quote_date) + timedelta(days=validity_days)
    left = (end - (today or date.today())).days
    return {"expires_on": end.isoformat(), "status": "expired" if left < 0 else "expiring" if left <= 7 else "valid"}


def comparison(con) -> list[dict]:
    """One block per product or approved-equivalent group.

    Prices are only ever compared within the same currency AND unit. A price change is
    only computed for the same product from the same supplier.
    """
    rows = con.execute("""
        SELECT i.id item_id, i.unit_price, i.unit, i.quantity, i.availability, i.reference, i.brand,
               p.id product_id, p.name, p.reference product_reference, p.group_id, g.note, g.approved_by,
               q.id quotation_id, q.number, q.date, q.currency, q.validity_days, q.transport_terms,
               q.payment_terms, s.name supplier
        FROM items i JOIN products p ON p.id=i.product_id JOIN quotations q ON q.id=i.quotation_id
        JOIN suppliers s ON s.id=q.supplier_id LEFT JOIN groups g ON g.id=p.group_id
        ORDER BY q.date, i.id""").fetchall()
    blocks: dict[str, dict] = {}
    for row in rows:
        key = f"g{row['group_id']}" if row["group_id"] else f"p{row['product_id']}"
        block = blocks.setdefault(key, {"key": key, "group_note": row["note"], "approved_by": row["approved_by"],
                                        "products": {}, "offers": []})
        block["products"][row["product_id"]] = {"id": row["product_id"], "name": row["name"],
                                                "reference": row["product_reference"]}
        offer = dict(row) | expiry(row["date"], row["validity_days"])
        for unwanted in ("note", "approved_by", "group_id"):
            offer.pop(unwanted)
        block["offers"].append(offer)

    for block in blocks.values():
        block["products"] = list(block["products"].values())
        history: dict[tuple, list] = {}
        for offer in block["offers"]:
            offer["change_percent"] = None
            series = history.setdefault((offer["product_id"], offer["supplier"], offer["currency"], offer["unit"]), [])
            earlier = [o for o in series if o["date"] < offer["date"]]
            if earlier:
                old = Decimal(earlier[-1]["unit_price"])
                if old:
                    offer["change_percent"] = f"{(Decimal(offer['unit_price']) - old) / old * 100:.2f}"
            series.append(offer)
        # Savings look at the latest offer of each product from each supplier.
        by_market: dict[tuple, list] = {}
        for (_, _, currency, unit), series in history.items():
            by_market.setdefault((currency, unit), []).append(series[-1])
        block["savings"] = []
        for (currency, unit), latest in by_market.items():
            if len(latest) < 2:
                continue
            low = min(latest, key=lambda o: Decimal(o["unit_price"]))
            high = max(latest, key=lambda o: Decimal(o["unit_price"]))
            difference = Decimal(high["unit_price"]) - Decimal(low["unit_price"])
            if difference > 0:
                block["savings"].append({
                    "currency": currency, "unit": unit, "per_unit": money.text(difference),
                    "percent": f"{difference / Decimal(high['unit_price']) * 100:.1f}",
                    "cheapest": low, "highest": high,
                    "expired": "expired" in (low["status"], high["status"])})
    return list(blocks.values())
