"""租户电子印章处理和打印尺寸。仅保存红色印迹的透明 PNG。"""
import hashlib
import io

from PIL import Image, ImageOps, UnidentifiedImageError
from reportlab.lib.units import mm
from reportlab.platypus import Image as PdfImage
from sqlalchemy import select

from . import models

SEAL_KINDS = {"finance": "财务专用章", "company": "单位公章"}
CROPS = {"full", "top_left", "top_right", "bottom_left", "bottom_right"}
MAX_UPLOAD = 10 * 1024 * 1024
MAX_PIXELS = 20_000_000
PRINT_DIAMETER = 38 * mm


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
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def get_seal(db, kind: str):
    return db.scalar(select(models.CompanySeal).where(models.CompanySeal.kind == kind))


def pdf_seal(db, kind: str):
    seal = get_seal(db, kind)
    if seal is None:
        return None
    image = Image.open(io.BytesIO(seal.image_data))
    ratio = min(PRINT_DIAMETER / image.width, PRINT_DIAMETER / image.height)
    return PdfImage(io.BytesIO(seal.image_data), width=image.width * ratio,
                    height=image.height * ratio, hAlign="CENTER", kind="proportional")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
