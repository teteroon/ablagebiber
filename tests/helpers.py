import io

import pikepdf
from PIL import Image, ImageDraw, ImageFont


def text_image(lines, size=(1240, 1754)):
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 34)
    except OSError:
        font = ImageFont.load_default(size=34)
    y = 120
    for line in lines:
        d.text((110, y), line, fill="black", font=font)
        y += 60
    return img


def jpeg_bytes(img):
    b = io.BytesIO()
    img.save(b, format="JPEG", quality=92, dpi=(150, 150))
    return b.getvalue()


def text_pdf(lines):
    """PDF mit echter Textebene: braucht keine Texterkennung."""
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica, Encoding=pikepdf.Name.WinAnsiEncoding))
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    body = b"BT /F1 12 Tf 60 780 Td 18 TL " + b" ".join(b"(" + x.encode("cp1252") + b") Tj T*" for x in lines) + b" ET"
    page.Contents = pdf.make_stream(body)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


LETTER = [
    "Sparkasse Musterstadt",
    "Herrn Max Mustermann",
    "Musterstrasse 1, 12345 Musterstadt",
    "Datum: 14.03.2026",
    "Kontoauszug Nr. 3 / 2026",
    "Kontostand am 28.02.2026: 1.234,56 EUR",
    "Gutschrift Gehalt 2.500,00 EUR",
]
