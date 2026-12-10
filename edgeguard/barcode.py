"""Citirea codului de bare dintr-o poză făcută cu telefonul (pentru „Ce medicament țin în mână?").

Telefonul folosește aplicația lui de cameră (merge și fără HTTPS), iar Pi-ul decodează poza cu OpenCV
(python3-opencv din apt, ≥ 4.8: `cv2.barcode`). Poza nu se salvează nicăieri.
"""

from __future__ import annotations

import re
from typing import Any

from edgeguard.config import logger

MAX_PHOTO_BYTES = 8 * 1024 * 1024
_MAX_SIDE = 1600
_VALID = re.compile(r"^[0-9A-Za-z-]{4,64}$")


def _cv2() -> Any | None:
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception:  # pragma: no cover - lipsă OpenCV
        return None
    return cv2 if hasattr(cv2, "barcode") else None


def available() -> bool:
    return _cv2() is not None


def normalize_code(code: str) -> str:
    """Același produs poate fi citit ca EAN-13 („0" în față) sau UPC-A (fără): comparăm fără zerourile din față."""
    code = (code or "").strip()
    return (code.lstrip("0") or "0") if code.isdigit() else code.upper()


def _variants(cv2: Any, gray: Any):  # noqa: ANN202
    yield gray
    yield cv2.GaussianBlur(gray, (5, 5), 0)
    yield cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    yield cv2.copyMakeBorder(gray, 200, 200, 200, 200, cv2.BORDER_CONSTANT, value=200)
    yield cv2.equalizeHist(gray)
    yield cv2.resize(gray, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_LINEAR)


def decode_codes(data: bytes) -> list[str]:
    """Codurile (EAN/UPC/Code128 și QR) găsite în imagine; listă goală dacă nu se găsește nimic."""
    cv2 = _cv2()
    if cv2 is None or not data or len(data) > MAX_PHOTO_BYTES:
        return []
    import numpy as np

    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return []
    h, w = img.shape[:2]
    scale = _MAX_SIDE / max(h, w)
    if scale < 1:
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    found: list[str] = []
    try:
        detector = cv2.barcode.BarcodeDetector()
        # Fotografiile reale diferă mult (claritate, distanță); încercăm câteva variante ieftine.
        for candidate in _variants(cv2, gray):
            ok, infos, _types, _pts = detector.detectAndDecodeWithType(candidate)
            if ok:
                found += [i for i in infos if i]
            if found:
                break
    except Exception as exc:  # pragma: no cover - imagine neobișnuită
        logger.debug("Decodare cod de bare eșuată: %s", exc)
    if not found:
        try:
            text, _pts, _ = cv2.QRCodeDetector().detectAndDecode(gray)
            if text:
                found.append(text)
        except Exception:  # pragma: no cover
            pass
    return list(dict.fromkeys(c.strip() for c in found if _VALID.match(c.strip())))
