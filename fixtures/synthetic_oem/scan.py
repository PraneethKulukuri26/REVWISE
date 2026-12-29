"""Turn a PDF into what a scanner would make of it: tilted, grainy pictures without any text.

uv run python -m fixtures.synthetic_oem.scan    # writes the sample scan in scanned/
"""

from pathlib import Path

import numpy as np
import pymupdf

CORRECTED = Path(__file__).with_name("corrected")
SCANNED = Path(__file__).with_name("scanned")


def scan(data: bytes, tilt: float = 0.0, dpi: int = 200, quality: int = 60, grain: float = 6.0) -> bytes:
    noise = np.random.default_rng(1)
    with pymupdf.open(stream=data, filetype="pdf") as source, pymupdf.open() as result:
        for page in source:
            pixmap = page.get_pixmap(dpi=dpi, colorspace="gray")
            picture = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.stride)
            picture = np.clip(picture * 0.93 + noise.normal(0, grain, picture.shape), 0, 255)
            gray = pymupdf.Pixmap(
                pymupdf.csGRAY, pixmap.stride, pixmap.height, picture.astype(np.uint8).tobytes(), False
            )
            with pymupdf.open() as flat:
                sheet = flat.new_page(width=page.rect.width, height=page.rect.height)
                sheet.insert_image(sheet.rect, stream=gray.tobytes("jpeg", jpg_quality=quality))
                target = result.new_page(width=page.rect.width, height=page.rect.height)
                target.show_pdf_page(target.rect, flat, 0, rotate=tilt)
        return result.tobytes(garbage=3, deflate=True, no_new_id=True)


def main() -> None:
    original = (CORRECTED / "PX40-service-manual-r3.pdf").read_bytes()
    SCANNED.mkdir(exist_ok=True)
    path = SCANNED / "PX40-service-manual-r3-scan.pdf"
    path.write_bytes(scan(original, tilt=0.7, dpi=150))
    print(path.name, path.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
