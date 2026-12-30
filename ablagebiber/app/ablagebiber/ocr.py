"""Konvertierung und Texterkennung ohne LLM.

- Bilder (inkl. HEIC) werden zu einseitigen PDFs.
- OCRmyPDF + Tesseract legen eine unsichtbare Textebene ins PDF. Seiten mit
  vorhandenem Text werden übersprungen. Ergebnis: durchsuchbares PDF, das
  Suchfunktionen indizieren.
- Textextraktion und Seiten-Rendering für pHash via pypdfium2.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
from PIL import Image, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover - optional im Test
    pillow_heif = None

try:
    import img2pdf
except Exception:  # pragma: no cover - optional
    img2pdf = None

log = logging.getLogger(__name__)

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp"}
PDF_EXT = {".pdf"}
OFFICE_EXT = {".pages", ".numbers", ".key", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"}
SUPPORTED = IMAGE_EXT | PDF_EXT | OFFICE_EXT


class Unprocessable(Exception):
    """Datei kann dauerhaft nicht verarbeitet werden (verschlüsselt, defekt, leer)."""


@dataclass
class OcrResult:
    pdf: bytes
    text: str
    pages: int
    page_texts: list[str]
    ocr_applied: bool


def _img2pdf(data: bytes) -> bytes | None:
    """JPEG/PNG verlustfrei einbetten (img2pdf, kein Neukodieren). None = nicht möglich."""
    if img2pdf is None:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ("JPEG", "PNG") or getattr(img, "n_frames", 1) != 1:
            return None
        dpi = img.info.get("dpi", (0, 0))[0] or 300
        dpi = float(max(dpi, 150))  # Tesseract braucht eine plausible Auflösung
        return img2pdf.convert(data, layout_fun=img2pdf.get_fixed_dpi_layout_fun((dpi, dpi)),
                               rotation=img2pdf.Rotation.ifvalid)
    except Exception as e:  # z. B. PNG mit Alphakanal: Rückfall auf PIL
        log.debug("img2pdf nicht möglich, Rückfall auf PIL: %s", e)
        return None


def image_to_pdf(data: bytes) -> bytes:
    try:
        head = Image.open(io.BytesIO(data))
        too_big = head.width * head.height > MAX_PIXELS
    except Image.DecompressionBombError:
        too_big = True
    except Exception:
        too_big = False  # nicht lesbar: unten mit Meldung
    if too_big:
        raise Unprocessable("Bild zu groß")
    pdf = _img2pdf(data)
    if pdf is not None:
        return pdf
    try:
        img = Image.open(io.BytesIO(data))
        frames = []
        count = getattr(img, "n_frames", 1)
        if count > MAX_FRAMES:
            raise Unprocessable(f"Bild mit {count} Seiten, Grenze {MAX_FRAMES}")
        total = 0
        for i in range(count):
            img.seek(i)
            total += img.width * img.height
            if total > MAX_PIXELS:
                raise Unprocessable("Bild zu groß")
            fr = ImageOps.exif_transpose(img.copy())
            if fr.mode not in ("RGB", "L"):
                fr = fr.convert("RGB")
            frames.append(fr)
    except Unprocessable:
        raise
    except Exception as e:
        raise Unprocessable(f"Bild nicht lesbar: {e}") from e
    if not frames:
        raise Unprocessable("Bild ohne Inhalt")
    out = io.BytesIO()
    # 300 dpi als Annahme: Tesseract braucht eine plausible Auflösung.
    dpi = frames[0].info.get("dpi", (300, 300))[0] or 300
    frames[0].save(out, format="PDF", save_all=True, append_images=frames[1:], resolution=float(max(dpi, 150)))
    return out.getvalue()


# Ein defektes oder riesiges Dokument darf den einzigen Worker nicht blockieren.
MAX_PAGES = 200
OCR_TIMEOUT_S = 1800
# Speichergrenze: eine kleine Datei kann sonst riesige Bilder erzeugen.
MAX_PIXELS = 80_000_000
MAX_RENDER_PIXELS = 40_000_000
MAX_FRAMES = 50


def check_pdf(data: bytes) -> int:
    """Öffnet das PDF; entfernt leere Passwörter. Gibt Seitenzahl zurück."""
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            n = len(pdf.pages)
    except pikepdf.PasswordError as e:
        raise Unprocessable("PDF ist passwortgeschützt") from e
    except Exception as e:
        raise Unprocessable(f"PDF defekt: {e}") from e
    if n == 0:
        raise Unprocessable("PDF ohne Seiten")
    if n > MAX_PAGES:
        raise Unprocessable(f"PDF mit {n} Seiten, Grenze {MAX_PAGES}")
    return n


# Höchstens zwei Seiten parallel: jede weitere kostet in HA rund 90 MB RAM.
OCR_MAX_JOBS = 2


def ocr_jobs() -> int:
    return max(1, min(OCR_MAX_JOBS, (os.cpu_count() or 2) // 2))


# pdfium ist nicht threadsicher.
_PDFIUM_LOCK = threading.Lock()


def page_texts(data: bytes, max_pages: int | None = None) -> list[str]:
    with _PDFIUM_LOCK:
        return _page_texts(data, max_pages)


def _page_texts(data: bytes, max_pages: int | None = None) -> list[str]:
    doc = pdfium.PdfDocument(data)
    try:
        n = len(doc) if max_pages is None else min(len(doc), max_pages)
        out = []
        for i in range(n):
            page = doc[i]
            tp = page.get_textpage()
            out.append(tp.get_text_range() or "")
            tp.close()
            page.close()
        return out
    finally:
        doc.close()


def page_sizes(data: bytes, max_pages: int = 5) -> list[tuple[float, float]]:
    """Seitengrößen in pt (Breite, Höhe). Leer bei Fehlern."""
    with _PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except Exception:  # noqa: BLE001
            return []
        try:
            out = []
            for i in range(min(len(doc), max_pages)):
                page = doc[i]
                try:
                    out.append(tuple(page.get_size()))
                finally:
                    # Seiten explizit schließen: sonst räumt der GC sie in einem anderen Thread weg,
                    # während doc.close() über seine Kinder iteriert („Set changed size“).
                    page.close()
            return out
        finally:
            doc.close()


def render_page(data: bytes, index: int = 0, scale: float = 1.0) -> Image.Image:
    with _PDFIUM_LOCK:
        return _render_page(data, index, scale)


def _render_page(data: bytes, index: int = 0, scale: float = 1.0) -> Image.Image:
    doc = pdfium.PdfDocument(data)
    try:
        page = doc[index]
        width, height = page.get_size()
        scale = min(scale, (MAX_RENDER_PIXELS / max(1.0, width * height)) ** 0.5)
        img = page.render(scale=scale).to_pil()
        page.close()
        return img
    finally:
        doc.close()


def text_quality(text: str) -> float:
    """Anteil „wortartiger“ Zeichen; < 0.5 deutet auf Müll-Textebene hin."""
    if not text.strip():
        return 0.0
    good = sum(c.isalnum() or c.isspace() or c in ".,:;-/€%()" for c in text)
    return good / max(1, len(text))


async def run_ocrmypdf(pdf: bytes, languages: str, force: bool = False) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / "in.pdf", Path(td) / "out.pdf"
        src.write_bytes(pdf)
        args = [sys.executable, "-m", "ocrmypdf", "--language", languages,
                "--rotate-pages", "--output-type", "pdf", "--optimize", "1",
                "--jobs", str(ocr_jobs()), "--quiet", "--max-image-mpixels", str(MAX_PIXELS // 1_000_000)]
        if force:
            # Bestehende (schlechte) Textebene ersetzen.
            args += ["--redo-ocr"]
        else:
            args += ["--skip-text", "--deskew", "--clean"] if _has_unpaper() else ["--skip-text", "--deskew"]
        args += [str(src), str(dst)]
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=_ocr_env())
        try:
            _, err = await asyncio.wait_for(proc.communicate(), OCR_TIMEOUT_S)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise Unprocessable(f"OCRmyPDF nach {OCR_TIMEOUT_S // 60} Minuten abgebrochen") from None
        # 6 = bereits Text vorhanden (bei --skip-text kein Fehler), 0 = ok
        if proc.returncode == 0 and dst.exists():
            return dst.read_bytes()
        if proc.returncode == 6:
            return pdf
        msg = err.decode("utf-8", "replace")[-800:]
        if proc.returncode in (2, 8):  # InputFile / EncryptedPdf
            raise Unprocessable(f"OCRmyPDF: {msg}")
        raise RuntimeError(f"OCRmyPDF exit {proc.returncode}: {msg}")


def _ocr_env() -> dict[str, str]:
    """Der OCR-Prozess verarbeitet fremde Dateien und bekommt keine Zugangsdaten aus der Umgebung."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "OMP_THREAD_LIMIT", "TESSDATA_PREFIX",
            "PYTHONPATH", "VIRTUAL_ENV", "SYSTEMROOT")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _has_unpaper() -> bool:
    from shutil import which
    return which("unpaper") is not None


async def process(data: bytes, ext: str, languages: str = "deu+eng") -> OcrResult:
    ext = ext.lower()
    if ext in IMAGE_EXT:
        pdf = await asyncio.to_thread(image_to_pdf, data)
    elif ext in PDF_EXT:
        pdf = data
    else:
        raise Unprocessable(f"Format {ext} wird hier nicht verarbeitet")
    pages = await asyncio.to_thread(check_pdf, pdf)
    before = await asyncio.to_thread(page_texts, pdf)
    joined = "\n".join(before)
    need_ocr = any(len(t.strip()) < 20 for t in before)
    bad_layer = joined.strip() and text_quality(joined) < 0.5
    ocr_applied = False
    if need_ocr or bad_layer:
        pdf = await run_ocrmypdf(pdf, languages, force=bool(bad_layer and not need_ocr))
        ocr_applied = True
    texts = await asyncio.to_thread(page_texts, pdf)
    text = "\n\n".join(f"--- Seite {i + 1} ---\n{t.strip()}" for i, t in enumerate(texts))
    return OcrResult(pdf=pdf, text=text, pages=pages, page_texts=texts, ocr_applied=ocr_applied)
