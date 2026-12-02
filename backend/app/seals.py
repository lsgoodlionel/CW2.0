"""租户电子印章处理和打印尺寸。仅保存红色印迹的透明 PNG。"""
import hashlib
import io

from PIL import Image, ImageOps, UnidentifiedImageError
from reportlab.pdfbase import pdfmetrics
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, Paragraph, Image as PdfImage
from xml.sax.saxutils import escape
from sqlalchemy import select

from . import models

SEAL_KINDS = {"finance": "财务专用章", "company": "单位公章"}
CROPS = {"full", "top_left", "top_right", "bottom_left", "bottom_right"}
MAX_UPLOAD = 10 * 1024 * 1024
MAX_PIXELS = 20_000_000
PRINT_SIZES_MM = {"finance": 22, "company": 42}


def _square(image: Image.Image) -> Image.Image:
    side = max(image.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.alpha_composite(image, ((side - image.width) // 2, (side - image.height) // 2))
    return square


def prepare_seal(content: bytes, crop: str) -> bytes:
    if crop not in CROPS:
        raise ValueError("无效的印章选取范围")
    if not content or len(content) > MAX_UPLOAD:
        raise ValueError("图片大小须在 10 MB 以内")
    try:
        raw = Image.open(io.BytesIO(content))
        if raw.format not in {"JPEG", "PNG", "WEBP"} or raw.width * raw.height > MAX_PIXELS:
            raise ValueError("仅支持 2000 万像素以内的 JPEG、PNG 或 WebP 图片")
        image = ImageOps.exif_transpose(raw).convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取图片") from exc
    w, h = image.size
    if crop != "full":
        x = 0 if crop.endswith("left") else w // 2
        y = 0 if crop.startswith("top") else h // 2
        image = image.crop((x, y, x + w // 2, y + h // 2))
    # 仅保留明显的红色印迹；白底和照片阴影变成透明。
    pixels = image.load()
    bounds = [image.width, image.height, 0, 0]
    found = False
    for y in range(image.height):
        for x in range(image.width):
            r, g, b, a = pixels[x, y]
            strength = r - max(g, b)
            alpha = min(a, max(0, (strength - 18) * 255 // 95)) if r > 75 else 0
            if alpha:
                pixels[x, y] = (r, g, b, alpha)
                bounds = [min(bounds[0], x), min(bounds[1], y), max(bounds[2], x), max(bounds[3], y)]
                found = True
            else:
                pixels[x, y] = (0, 0, 0, 0)
    if not found:
        raise ValueError("选取范围内未找到红色印迹")
    image = image.crop((bounds[0], bounds[1], bounds[2] + 1, bounds[3] + 1))
    image.thumbnail((900, 900), Image.Resampling.LANCZOS)
    image = _square(image)
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def get_seal(db, kind: str):
    return db.scalar(select(models.CompanySeal).where(models.CompanySeal.kind == kind))


def pdf_seal(db, kind: str):
    seal = get_seal(db, kind)
    if seal is None:
        return None
    image = Image.open(io.BytesIO(seal.image_data)).convert("RGBA")
    image = _square(image)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    size = PRINT_SIZES_MM[kind] * mm
    return PdfImage(io.BytesIO(buffer.getvalue()), width=size, height=size)


class StampedCompanyName(Flowable):
    """将透明印章盖在企业名称正文上，保留原文可检索和复制。"""

    def __init__(self, name: str, style, seal: PdfImage, label: str = "企业名称："):
        super().__init__()
        self.paragraph = Paragraph(f"{escape(label)}{escape(name)}", style)
        self.style = style
        self.seal = seal
        self.label = label

    def wrap(self, availWidth, availHeight):
        self.width = availWidth
        _, text_height = self.paragraph.wrap(availWidth, availHeight)
        self.text_height = text_height
        self.height = max(text_height, self.seal.drawHeight) + 2 * mm
        return self.width, self.height

    def draw(self):
        self.paragraph.drawOn(self.canv, 0, (self.height - self.text_height) / 2)
        label_width = pdfmetrics.stringWidth(self.label, self.style.fontName, self.style.fontSize)
        self.seal.drawOn(self.canv, label_width + 2 * mm,
                         (self.height - self.seal.drawHeight) / 2)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
