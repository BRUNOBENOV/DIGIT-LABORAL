"""Letterhead for employer-issued copies only. No writes or external logos."""
from io import BytesIO
from pathlib import Path
import re
import unicodedata

import reportlab
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .logo_presentation import prepare_logo_thumbnail

NAVY = "#234668"
SIZE = (645, 255)
EMPLOYER_DOCUMENTS = frozenset({
    "recibo_salario", "recibo_vacaciones", "liquidacion_final", "notificacion_vacaciones",
    "usufructo_vacaciones", "aguinaldo_anual", "aguinaldo_proporcional",
})


def initials(name):
    text = unicodedata.normalize("NFKD", str(name or "").upper()).encode("ascii", "ignore").decode()
    text = re.sub(r"\b(?:S\.?\s*R\.?\s*L|S\.?\s*A\.?\s*E\.?\s*C\.?\s*A|S\.?\s*A|E\.?\s*A\.?\s*S)\.?\s*$", "", text.strip())
    words = [w for w in re.findall("[A-Z0-9]+", text) if w not in {"DE", "LA", "Y", "DEL", "EL", "LOS", "LAS"}]
    return "".join(w[0] for w in words[:3]) if len(words) > 1 else words[0][:2] if words else ""


def receipt_logo(name, source=None):
    """Fit the complete artwork in a fixed print box, or typeset a monogram."""
    canvas = Image.new("RGB", SIZE, "white")
    thumbnail = prepare_logo_thumbnail(source, profile=True)
    artwork = None
    if thumbnail:
        with Image.open(BytesIO(thumbnail)) as png:
            artwork = ImageOps.contain(png.convert("RGBA"), SIZE, method=Image.Resampling.LANCZOS)
        visible = Image.new("RGB", artwork.size, "white")
        visible.paste(artwork, mask=artwork.getchannel("A"))
        light = visible.convert("L").getextrema()[0] > 242
        if light and artwork.getchannel("A").getextrema()[0] == 255:
            artwork = None
        elif light:
            canvas.paste(NAVY, (0, 0, *SIZE))
    if artwork is not None:
        canvas.paste(artwork, ((SIZE[0]-artwork.width)//2, (SIZE[1]-artwork.height)//2), artwork)
    else:
        letters = initials(name)
        if not letters:
            return None
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((202, 7, 442, 247), radius=44, fill=NAVY)
        font = ImageFont.truetype(str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf"),
                                  86 if len(letters) == 3 else 122)
        draw.text((322, 122), letters, fill="white", anchor="mm", font=font)
        draw.rounded_rectangle((275, 204, 369, 214), radius=5, fill="#6FD6BC")
    buf = BytesIO()
    canvas.save(buf, "PNG")
    return buf.getvalue()


def company_logo(company):
    brand = getattr(company, "branding", None)
    return receipt_logo(getattr(company, "legal_name", None), getattr(brand, "logo_bytes", None))
