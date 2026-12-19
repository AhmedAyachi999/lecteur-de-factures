"""Scans -> upright page images."""
import io
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}


def load_pages(path):
    """Yield one image per page. Each PDF page is treated as one invoice."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        doc = pdfium.PdfDocument(str(path))
        try:
            for page in doc:
                yield page.render(scale=250 / 72).to_pil().convert("RGB")
        finally:
            doc.close()
    else:
        with Image.open(path) as im:
            yield ImageOps.exif_transpose(im).convert("RGB")


def _stripes(gray):
    """How strongly the rows alternate between text and white."""
    h = gray.height
    col = list(gray.resize((1, h), Image.BOX).tobytes())
    return sum((a - b) ** 2 for a, b in zip(col, col[1:])) / h


def is_sideways(image):
    """Text lines make horizontal stripes on an upright page."""
    g = ImageOps.grayscale(image)
    g.thumbnail((1000, 1000))
    # Ignore the edges (scan borders) and flatten pale show-through.
    w, h = g.size
    g = g.crop((w // 12, h // 12, w - w // 12, h - h // 12)).point(lambda v: 0 if v < 170 else 255)
    return _stripes(g.transpose(Image.ROTATE_90)) > 2 * _stripes(g)


def fit(image, long_side):
    im = image.copy()
    im.thumbnail((long_side, long_side), Image.LANCZOS)
    return im


def clean(image):
    """More contrast: pale show-through from the back of the page goes white."""
    g = ImageOps.grayscale(image)
    return g.point(lambda v: 255 if v > 185 else int(v * 0.85)).convert("RGB")


def to_png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()
