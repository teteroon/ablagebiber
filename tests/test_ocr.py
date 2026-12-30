import asyncio
import shutil

import pytest

from ablagebiber import ocr
from helpers import LETTER, jpeg_bytes, text_image

needs_tess = pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract fehlt")


@needs_tess
def test_image_ocr_produces_searchable_pdf():
    res = asyncio.run(ocr.process(jpeg_bytes(text_image(LETTER)), ".jpg", "deu"))
    assert res.ocr_applied and res.pages == 1
    assert res.pdf.startswith(b"%PDF")
    joined = " ".join(res.page_texts)
    assert "Kontoauszug" in joined and "Mustermann" in joined
    # Textebene steckt im PDF selbst (Spotlight-durchsuchbar)
    assert "Sparkasse" in " ".join(ocr.page_texts(res.pdf))


def test_encrypted_or_broken_pdf_is_unprocessable():
    with pytest.raises(ocr.Unprocessable):
        asyncio.run(ocr.process(b"%PDF-1.4 kaputt", ".pdf"))
    with pytest.raises(ocr.Unprocessable):
        asyncio.run(ocr.process(b"keinbild", ".png"))


def test_text_quality():
    assert ocr.text_quality("Hallo Welt, alles gut.") > 0.9
    assert ocr.text_quality("\x02\x03\x04ÿþ\x05") < 0.5
