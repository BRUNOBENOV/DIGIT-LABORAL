import io
from pathlib import Path

from PIL import Image, ImageDraw

from app.logo_presentation import prepare_company_logo, trim_logo_margins


def png(image):
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_white_artwork_on_transparent_background_is_preserved():
    image = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((4, 5, 15, 14), fill=(255, 255, 255, 128))
    cropped = trim_logo_margins(image)
    assert cropped.size == (12, 10)
    result = Image.open(io.BytesIO(prepare_company_logo(png(image), background="transparent")))
    assert result.getpixel((550, 180)) == (255, 255, 255, 128)


def test_opaque_white_padding_is_trimmed():
    image = Image.new("RGB", (200, 100), "white")
    ImageDraw.Draw(image).rectangle((50, 25, 149, 74), fill="navy")
    assert trim_logo_margins(image).size == (100, 50)


def test_contain_at_maximum_scale_preserves_all_four_edges():
    image = Image.new("RGBA", (1000, 100), "red")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 19, 99), fill="blue")
    draw.rectangle((980, 0, 999, 99), fill="green")
    result = Image.open(io.BytesIO(prepare_company_logo(png(image), scale=140, background="transparent")))
    assert result.getpixel((0, 180))[:3] == (0, 0, 255)
    assert result.getpixel((1099, 180))[:3] == (0, 128, 0)


def test_invalid_logo_does_not_break_document_export():
    assert prepare_company_logo(b"not an image") is None


def test_navigation_uses_five_inline_icons():
    base = (Path(__file__).resolve().parents[1] / "app/templates/base.html").read_text(encoding="utf-8")
    assert base.count('class="workspace-group-symbol" aria-hidden="true"><svg') == 5
    assert 'class="workspace-group-symbol">01' not in base


def test_legacy_padded_square_thumbnail_uses_artwork_not_canvas():
    from app.logo_presentation import prepare_logo_thumbnail
    original = Image.new("RGBA", (1100, 360), (255, 255, 255, 0))
    ImageDraw.Draw(original).rectangle((525, 155, 574, 204), fill="navy")
    result = Image.open(io.BytesIO(prepare_logo_thumbnail(png(original))))
    assert result.size == (50, 50)
    assert result.getpixel((25, 25))[:3] == (0, 0, 128)


def test_new_square_logo_retains_natural_resolution_and_ratio():
    from app.logo_presentation import normalize_logo_source
    original = Image.new("RGBA", (900, 900), "navy")
    data, mime = normalize_logo_source(png(original))
    assert mime == "image/png"
    assert Image.open(io.BytesIO(data)).size == (900, 900)


def test_letterhead_gives_square_logos_taller_visible_area():
    source = png(Image.new("RGBA", (500, 500), "navy"))
    result = Image.open(io.BytesIO(prepare_company_logo(source, purpose="letterhead", background="transparent")))
    assert result.size == (1200, 600)
    x0, y0, x1, y1 = result.getchannel("A").getbbox()
    assert x1-x0 == y1-y0 == 540


def test_card_thumbnail_preserves_wide_logo():
    from app.logo_presentation import prepare_logo_thumbnail
    source = png(Image.new("RGBA", (1000, 200), "navy"))
    result = Image.open(io.BytesIO(prepare_logo_thumbnail(source)))
    assert result.size == (320, 64)
