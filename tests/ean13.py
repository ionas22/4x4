"""Generator minimal de imagini EAN-13 pentru teste (fără dependențe în afară de numpy/OpenCV)."""

from __future__ import annotations

L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
G = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"]
R = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"]
PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def with_checksum(first12: str) -> str:
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    return first12 + str((10 - total % 10) % 10)


def ean13_png(code: str, module: int = 4, height: int = 220, rotate: float = 0.0, noise: bool = False) -> bytes:
    import cv2
    import numpy as np

    bits = "101"
    for i, d in enumerate(code[1:7]):
        bits += (L if PARITY[int(code[0])][i] == "L" else G)[int(d)]
    bits += "01010"
    for d in code[7:]:
        bits += R[int(d)]
    bits += "101"
    quiet = 12 * module
    img = np.full((height + 2 * quiet, len(bits) * module + 2 * quiet), 255, dtype=np.uint8)
    for i, b in enumerate(bits):
        if b == "1":
            img[quiet : quiet + height, quiet + i * module : quiet + (i + 1) * module] = 0
    img = cv2.copyMakeBorder(img, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=230)
    if rotate:
        h, w = img.shape
        m = cv2.getRotationMatrix2D((w / 2, h / 2), rotate, 1.0)
        img = cv2.warpAffine(img, m, (w, h), borderValue=230)
    if noise:
        rng = np.random.default_rng(1)
        img = np.clip(img.astype(np.int16) + rng.normal(0, 18, img.shape), 0, 255).astype(np.uint8)
        img = cv2.GaussianBlur(img, (3, 3), 0)
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    return buf.tobytes()
