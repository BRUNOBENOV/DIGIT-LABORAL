"""Render stored company logos with consistent, non-destructive presentation."""
from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageOps

_CANVAS = (1100, 360)
_BASE_BOX = (980, 280)
_DOCUMENT_CANVAS = (1200, 600)
_DOCUMENT_BOX = (1120, 540)
_BACKGROUNDS = {
    "white": (255, 255, 255, 255),
    "transparent": (255, 255, 255, 0),
    "soft": (232, 239, 252, 255),
    "navy": (11, 45, 120, 255),
}


def trim_logo_margins(image: Image.Image) -> Image.Image:
    """Remove empty margins without removing white artwork on transparent logos."""
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    bounds = alpha.getbbox()
    if not bounds:
        raise ValueError("Logo is fully transparent")
    rgba = rgba.crop(bounds)
    # Only trim a near-white background on opaque artwork with white corners.
    if rgba.getchannel("A").getextrema() == (255, 255):
        rgb = rgba.convert("RGB")
        w, h = rgb.size
        corners = [rgb.getpixel(p) for p in ((0, 0), (w-1, 0), (0, h-1), (w-1, h-1))]
        if all(min(pixel) >= 245 for pixel in corners):
            diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, "white"))
            mask = ImageChops.lighter(ImageChops.lighter(diff.getchannel("R"), diff.getchannel("G")), diff.getchannel("B"))
            bounds = mask.point(lambda v: 255 if v > 12 else 0).getbbox()
            if bounds:
                rgba = rgba.crop(bounds)
    return rgba


def prepare_company_logo(
    logo_bytes: bytes | None,
    *,
    fit: str = "contain",
    scale: int = 100,
    alignment: str = "center",
    background: str = "white",
    purpose: str = "legacy",
) -> bytes | None:
    """Return a presentation-ready PNG without mutating the stored image."""
    if not logo_bytes:
        return None
    fit = fit if fit in {"contain", "cover"} else "contain"
    alignment = alignment if alignment in {"left", "center", "right"} else "center"
    background = background if background in _BACKGROUNDS else "white"
    try:
        scale = max(60, min(140, int(scale or 100)))
        with Image.open(io.BytesIO(logo_bytes)) as opened:
            image = trim_logo_margins(ImageOps.exif_transpose(opened))
        canvas_size, base_box = (_DOCUMENT_CANVAS, _DOCUMENT_BOX) if purpose == "letterhead" else (_CANVAS, _BASE_BOX)
        target = tuple(max(1, round(d * scale / 100)) for d in base_box)
        if fit == "cover":
            resized = ImageOps.fit(image, target, method=Image.Resampling.LANCZOS)
        else:
            # Clamp the complete image to the physical canvas, even at 140%.
            resized = ImageOps.contain(image, tuple(min(a, b) for a, b in zip(target, canvas_size)), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", canvas_size, _BACKGROUNDS[background])
        x = 0 if alignment == "left" else canvas_size[0] - resized.width if alignment == "right" else (canvas_size[0] - resized.width) // 2
        y = (canvas_size[1] - resized.height) // 2
        canvas.alpha_composite(resized, (x, y))
        output = io.BytesIO()
        canvas.save(output, format="PNG", optimize=True)
        return output.getvalue()
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return None


def _artwork_png(image: Image.Image, maximum: tuple[int, int]) -> bytes:
    # thumbnail() never interpolates a low-resolution original on upload.
    image.thumbnail(maximum, Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def normalize_logo_source(content: bytes) -> tuple[bytes, str]:
    """Keep the natural aspect ratio and useful resolution of new uploads."""
    with Image.open(io.BytesIO(content)) as opened:
        if opened.width * opened.height > 25_000_000:
            raise ValueError("Logo exceeds pixel limit")
        image = trim_logo_margins(ImageOps.exif_transpose(opened))
    return _artwork_png(image, (1600, 1600)), "image/png"


def prepare_logo_thumbnail(content: bytes | None, *, profile: bool = False) -> bytes | None:
    """Recover visible artwork from old padded logos without altering the source."""
    if not content:
        return None
    try:
        with Image.open(io.BytesIO(content)) as opened:
            if opened.width * opened.height > 25_000_000:
                return None
            image = trim_logo_margins(ImageOps.exif_transpose(opened))
        return _artwork_png(image, (800, 800) if profile else (320, 320))
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return None
