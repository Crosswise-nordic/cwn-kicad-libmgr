"""Make the app / toolbar / PCM icons from the CrossWise mark.

    "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/make_icons.py

Design system: the mark is always brand blue (#5271FF), never recoloured; dark
grounds are CrossWise Navy (#1A2150). So the icon is the blue mark on a navy
rounded tile. The mark's lines are thin, so small sizes are drawn thicker.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ASSETS = Path(__file__).resolve().parent.parent / "cwn_libmgr" / "assets"
NAVY = (0x1A, 0x21, 0x50, 255)
BRAND = (0x52, 0x71, 0xFF, 255)
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def icon(src: Image.Image, size: int) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle([0, 0, size - 1, size - 1], radius=max(2, int(size * 0.22)), fill=NAVY)
    thick = 0 if size > 64 else (31 if size <= 20 else 21 if size <= 32 else 11 if size <= 48 else 9)
    alpha = src.split()[3]
    if thick:
        alpha = alpha.filter(ImageFilter.MaxFilter(thick))
    pad = max(1, int(size * 0.14))
    mark = Image.new("RGBA", src.size, BRAND)
    mark.putalpha(alpha)
    im.alpha_composite(mark.resize((size - 2 * pad,) * 2, Image.Resampling.LANCZOS), (pad, pad))
    return im


def main():
    src = Image.open(ASSETS / "mark.png").convert("RGBA")
    src = src.crop(src.getbbox())
    w, h = src.size
    sq = Image.new("RGBA", (max(w, h),) * 2, (0, 0, 0, 0))
    sq.paste(src, ((sq.width - w) // 2, (sq.height - h) // 2))
    images = {s: icon(sq, s) for s in SIZES}
    images[24].save(ASSETS / "icon_24.png")
    images[64].save(ASSETS / "icon_64.png")
    images[256].save(ASSETS / "icon.ico", sizes=[(s, s) for s in SIZES],
                     append_images=[images[s] for s in SIZES[:-1]])
    print("icons written to", ASSETS)


if __name__ == "__main__":
    main()
