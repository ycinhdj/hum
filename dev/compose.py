"""README images from dev/shoot.py output: framed single shots and a three-phone hero on hum's glow."""
import os
import sys

from PIL import Image, ImageDraw, ImageFilter

from hum import art

src, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
if os.environ.get("PAIR"):                         # PAIR=a,b NAME=x: two shots side by side -> x.png
    names = os.environ["PAIR"].split(",")
    raws = [Image.open(f"{src}/{n}-raw.png") for n in names]
    s = 0.62
    raws = [r.resize((int(r.width * s), int(r.height * s)), Image.LANCZOS) for r in raws]
    gap, pad = 56, 80
    W, H = sum(r.width for r in raws) + gap * (len(raws) - 1) + pad * 2, max(r.height for r in raws) + pad * 2
    img = art.glow_image(W // 8, H // 8).resize((W, H), Image.BICUBIC)
    x = pad
    for r in raws:
        mask = Image.new("L", r.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, r.width - 1, r.height - 1], 26, fill=255)
        shadow = Image.new("L", (W, H), 0)
        ImageDraw.Draw(shadow).rounded_rectangle([x, pad + 16, x + r.width, pad + r.height + 16], 26, fill=180)
        img = Image.composite(Image.new("RGB", (W, H)), img, shadow.filter(ImageFilter.GaussianBlur(24)))
        img.paste(r, (x, pad), mask)
        x += r.width + gap
    img.save(f"{out}/{os.environ.get('NAME', 'pair')}.png", optimize=True)
    sys.exit()
raws = [Image.open(f"{src}/{n}-raw.png") for n in os.environ.get("HERO", "lyrics,player,search").split(",")]
s = 0.62
raws = [r.resize((int(r.width * s), int(r.height * s)), Image.LANCZOS) for r in raws]
gap, pad = 56, 90
W, H = sum(r.width for r in raws) + gap * 2 + pad * 2, raws[0].height + pad * 2 + 40
img = art.glow_image(W // 8, H // 8).resize((W, H), Image.BICUBIC)
x = pad
for i, r in enumerate(raws):
    y = pad + (0 if i == 1 else 40)                # the middle phone sits higher
    mask = Image.new("L", r.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, r.width - 1, r.height - 1], 26, fill=255)
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).rounded_rectangle([x, y + 16, x + r.width, y + r.height + 16], 26, fill=180)
    img = Image.composite(Image.new("RGB", (W, H)), img, shadow.filter(ImageFilter.GaussianBlur(24)))
    img.paste(r, (x, y), mask)
    x += r.width + gap
img.save(f"{out}/hero.png", optimize=True)
for n in ("player", "lyrics", "search", "queue"):
    Image.open(f"{src}/{n}.png").save(f"{out}/{n}.png", optimize=True)
