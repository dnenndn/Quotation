"""Offline text recognition for scanned pages and photos (RapidOCR)."""
import logging

_engine = None


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import rapidocr  # noqa: F401
    except Exception:  # missing package or missing Windows DLL
        return False
    return True


def read_image(image: bytes, scale: float) -> list[tuple]:
    """Return words as (x0, y0, x1, y1, text, score) in page points.

    OCR returns phrases; they are split into words so the column reader can treat
    scans and normal PDFs the same way.
    """
    global _engine
    if _engine is None:
        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        _engine = RapidOCR()
    result = _engine(image)
    words = []
    if result.boxes is None:
        return words
    for box, text, score in zip(result.boxes, result.txts, result.scores):
        left, right = float(box[0][0]) * scale, float(box[1][0]) * scale
        middle = (float(box[0][1]) + float(box[2][1])) / 2 * scale
        width = (right - left) / max(len(text), 1)
        position = 0
        for part in text.split():
            position = text.index(part, position)
            start = left + position * width
            words.append((start, middle - 4, start + len(part) * width, middle + 4, part, float(score)))
            position += len(part)
    return words
