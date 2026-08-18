"""PDF opening (with repair), page rendering and region cropping."""
from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path
from typing import Optional

import pymupdf

from .config import CONFIG
from .model import Region

log = logging.getLogger(__name__)
pymupdf.TOOLS.mupdf_display_errors(False)


class PdfDoc:
    """Wrapper around a PyMuPDF document that transparently repairs broken files."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.repaired = False
        self._page_render_cache: dict[tuple[int, int], bytes | None] = {}
        self.doc = self._open()

    def _open(self) -> pymupdf.Document:
        try:
            doc = pymupdf.open(self.path)
            _ = doc[0].get_text()          # force a parse of page 1
            len(doc)
            return doc
        except Exception as exc:           # noqa: BLE001 - any parse failure -> repair
            log.warning("pymupdf failed on %s (%s); attempting pikepdf repair", self.path.name, exc)
            import pikepdf
            with pikepdf.open(self.path) as pdf:
                buf = io.BytesIO()
                pdf.save(buf)
            doc = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
            self.repaired = True
            return doc

    # -- basics -------------------------------------------------------------
    def __len__(self) -> int:
        return len(self.doc)

    def page(self, i: int) -> pymupdf.Page:
        return self.doc[i]

    def close(self) -> None:
        try:
            self.doc.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "PdfDoc":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def page_text(self, i: int) -> str:
        try:
            return self.doc[i].get_text()
        except Exception:  # noqa: BLE001
            return ""

    def all_text(self, max_pages: Optional[int] = None) -> str:
        n = len(self.doc) if max_pages is None else min(len(self.doc), max_pages)
        return "".join(self.page_text(i) for i in range(n))

    def text_chars_per_page(self, sample: int = 8) -> float:
        n = min(len(self.doc), sample)
        if n == 0:
            return 0.0
        return sum(len(self.page_text(i)) for i in range(n)) / n

    # -- rendering ----------------------------------------------------------
    def render_region(self, region: Region, dpi: Optional[int] = None,
                      pad: Optional[float] = None) -> Optional[bytes]:
        png, _clip = self.render_region_clip(region, dpi=dpi, pad=pad)
        return png

    def render_region_clip(self, region: Region, dpi: Optional[int] = None,
                           pad: Optional[float] = None):
        """Render a region and also return the exact clip rectangle used.

        The clip origin is needed to map pixel coordinates found inside the
        rendered bitmap back to PDF points.
        """
        dpi = dpi or CONFIG.crop_dpi
        pad = CONFIG.crop_pad_pt if pad is None else pad
        if not region.valid():
            return None, None
        try:
            page = self.doc[region.page]
        except Exception:  # noqa: BLE001
            return None, None
        pr = page.rect
        clip = pymupdf.Rect(
            max(pr.x0, region.x0 - pad), max(pr.y0, region.y0 - pad),
            min(pr.x1, region.x1 + pad), min(pr.y1, region.y1 + pad),
        )
        if clip.width < 2 or clip.height < 2:
            return None, None
        try:
            pix = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
        except Exception as exc:  # noqa: BLE001
            log.warning("render failed %s p%d: %s", self.path.name, region.page, exc)
            return None, None
        return pix.tobytes("png"), (clip.x0, clip.y0, clip.x1, clip.y1)

    def render_page(self, index: int, dpi: Optional[int] = None) -> Optional[bytes]:
        dpi = dpi or CONFIG.ocr_dpi
        key = (index, dpi)
        if key in self._page_render_cache:
            return self._page_render_cache[key]
        try:
            png = self.doc[index].get_pixmap(dpi=dpi, alpha=False).tobytes("png")
            self._page_render_cache[key] = png
            return png
        except Exception:  # noqa: BLE001
            self._page_render_cache[key] = None
            return None


def sha1_of(path: str | Path, limit: int = 8 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        read = 0
        while read < limit:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            read += len(chunk)
    h.update(str(Path(path).stat().st_size).encode())
    return h.hexdigest()
