"""The one place a PDF page is drawn. pdfplumber draws through pdfium, which is not thread-safe: two draws at once on
two threads (a reading's OCR render and an extraction's page image, as resumed jobs do at start) abort the process
inside FPDF_LoadPage. Every draw in the process takes this lock, so pdfium runs on one thread at a time. Callers run
it in a worker thread (`asyncio.to_thread`), so a draw waiting here never blocks the event loop."""

from __future__ import annotations

import threading
from typing import Any, cast

from PIL import Image

_PDFIUM = threading.Lock()


def draw(page: Any, resolution: int) -> Image.Image:
    """The pdfplumber page drawn at `resolution` dpi. The lock covers opening the document in pdfium, loading the
    page, drawing it and closing it; the image returned is a copy pdfium no longer holds."""
    with _PDFIUM:
        return cast(Image.Image, page.to_image(resolution=resolution).original)
