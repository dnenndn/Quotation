"""Read unknown layouts with a model running on this PC through Ollama. Nothing leaves the machine.

The model only proposes values. Numbers and references that are not in the document are removed,
and an AI reading is never saved without a person confirming it.
"""
import json
import logging
import os
import re
import urllib.error
import urllib.request
from datetime import datetime

from . import money, readers

URL = "http://127.0.0.1:11434"
MODEL = os.environ.get("IBB_AI_MODEL", "qwen3:4b")
CHUNK = 6000  # characters per request: small enough for an 8 GB PC
TIMEOUT = 1800
log = logging.getLogger("ibb")
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy

HEADER = ("supplier", "supplier_tax_id", "number", "date", "currency", "validity_days", "total_ht", "total_vat",
          "stamp_duty", "total_ttc", "transport_terms", "payment_terms")
ITEM = ("reference", "brand", "description", "quantity", "unit", "list_price", "discount", "unit_price",
        "line_total", "vat_rate", "availability")
NUMBERS = {"total_ht", "total_vat", "stamp_duty", "total_ttc", "quantity", "list_price", "discount",
           "unit_price", "line_total", "vat_rate"}


def _object(keys, required, **extra) -> dict:
    properties = {k: {"type": "string"} for k in keys} | extra
    return {"type": "object", "properties": properties, "required": list(required)}


# Only the essential fields are compulsory: writing empty ones wastes minutes on a slow PC.
SCHEMA = _object(HEADER, ("supplier", "number", "date", "total_ttc", "items"), items={
    "type": "array", "items": _object(ITEM, ("description", "quantity", "unit_price", "line_total"))})

PROMPT = """You copy data from a supplier quotation into fields. The text may be French, Italian or English.
Columns are separated by |. The customer is IDEAL BRIQUE: the supplier is the OTHER company.
Rules:
- Copy values exactly as printed. Never calculate, translate or guess. Leave out fields that are not there.
- items: one entry per priced product line. Do not include totals, section titles or legal text.
- unit_price is the price of one unit after discount; list_price is before discount. HT means without VAT.
- date as DD/MM/YYYY. currency as a 3-letter code.
Document:
"""


class Unavailable(Exception):
    """Ollama is not running or the model is not installed: try again later."""


def _request(path: str, body: dict | None = None, timeout: float = 3) -> dict:
    request = urllib.request.Request(URL + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
    with _local.open(request, timeout=timeout) as response:
        return json.loads(response.read())


def status() -> dict:
    if "cloud" in MODEL:
        return {"running": False, "installed": False, "model": MODEL}  # cloud models are refused
    try:
        names = [m.get("name", "") for m in _request("/api/tags").get("models", [])]
    except (OSError, ValueError):
        return {"running": False, "installed": False, "model": MODEL}
    return {"running": True, "installed": MODEL in names or f"{MODEL}:latest" in names, "model": MODEL}


def chat(text: str) -> dict:
    body = {"model": MODEL, "stream": False, "think": False, "format": SCHEMA, "keep_alive": "2m",
            "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [{"role": "user", "content": PROMPT + text}]}
    try:
        reply = _request("/api/chat", body, TIMEOUT)
    except urllib.error.HTTPError as error:
        raise ValueError(f"Ollama refused the request ({error.code})") from None
    except OSError as error:
        if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
            # Retrying would take just as long and block the other documents.
            raise ValueError(f"the model needed more than {TIMEOUT // 60} minutes") from None
        raise Unavailable(str(error)) from None
    return json.loads(reply["message"]["content"])


def chunks(pages: list[str]) -> list[str]:
    """Split on line ends so no line is cut in two."""
    result, current = [], ""
    for line in "\n".join(pages).splitlines():
        if current and len(current) + len(line) > CHUNK:
            result.append(current)
            current = ""
        current += line[:CHUNK] + "\n"
    return result + [current] if current.strip() else result


def _numbers_in(text: str) -> set:
    found = set()
    for pattern in (r"\d{1,3}(?:[ \u00a0.]\d{3})+(?:,\d+)?", r"\d{1,3}(?:,\d{3})+\.\d+", r"\d+(?:[.,]\d+)?"):
        for token in re.findall(pattern, text):
            try:
                found.add(money.parse(token))
            except ValueError:
                pass
    return found


def _squash(text: str) -> str:
    return "".join(text.split()).lower()


def verify(raw: dict, text: str) -> tuple[dict, int]:
    """Turn the model's answer into a draft, dropping what the document does not contain."""
    numbers, squashed, removed = _numbers_in(text), _squash(text), 0

    def clean(key, value):
        nonlocal removed
        value = str(value or "").strip()
        if not value:
            return ""
        if key in NUMBERS:
            try:
                number = money.parse(re.sub(r"[^\d.,\- ]", "", value))
            except ValueError:
                number = None
            if number is None or (number not in numbers and number != 0):
                removed += 1
                return ""
            return money.text(number)
        if key in ("reference", "number", "supplier_tax_id", "supplier") and _squash(value) not in squashed:
            removed += 1
            return ""
        return value

    draft = readers.empty_draft()
    for key in HEADER:
        if key == "date":
            printed = str(raw.get(key) or "").strip()
            if printed and printed in text:
                draft[key] = readers._iso_date(printed.replace("-", "/").replace(".", "/"))
        elif key == "currency":
            code = str(raw.get(key) or "").strip().upper()
            draft[key] = code if re.fullmatch("[A-Z]{3}", code) else "TND"
        elif key == "validity_days":
            days = str(raw.get(key) or "").strip()
            draft[key] = days if days.isdigit() else ""
        else:
            draft[key] = clean(key, raw.get(key))
    for line in raw.get("items") or []:
        item = readers.empty_item()
        for key in ITEM:
            item[key] = clean(key, line.get(key))
        item["unit"] = item["unit"] or "pcs"
        quantity, total = money.parse(item["quantity"]), money.parse(item["line_total"])
        if not item["unit_price"] and quantity and total is not None:
            item["unit_price"] = money.text(total / quantity)
        if item["description"] or item["reference"]:
            draft["items"].append(item)
    return draft, removed


def extract(pages: list[str]) -> tuple[dict, list[str]]:
    parts = chunks(pages)
    if len(parts) > 8:
        raise ValueError("The document is too long for AI reading")
    merged: dict = {"items": []}
    for part in parts:
        answer = chat(part)
        for key in HEADER:
            if answer.get(key):
                # Header fields come first in a document; totals come last.
                if key.startswith("total") or key == "stamp_duty" or not merged.get(key):
                    merged[key] = answer[key]
        merged["items"].extend(answer.get("items") or [])
    draft, removed = verify(merged, "\n".join(pages))
    notes = [f"Read by local AI ({MODEL}, {datetime.now():%d/%m %H:%M}): compare every value with the original"]
    if removed:
        notes.append(f"{removed} value(s) the AI gave were not in the document and were removed")
    return draft, notes
