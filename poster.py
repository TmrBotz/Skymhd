"""Landscape thumbnail: left side details, right side poster (movie page se scrape)."""
import io
import os
import re
import random
import logging
import threading
from collections import OrderedDict
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup
from fastapi import APIRouter, Response
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

log = logging.getLogger("skymovieshd")

W, H = 1280, 720
CACHE_MAX = 50
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_RENDER_SLOTS = threading.Semaphore(3)

FONT_DIR = "/usr/share/fonts/truetype/dejavu/"
EMOJI_FONT = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"

CHANNEL = "@SkyHub4u"
WATERMARKS = [   # har poster par random ek line
    ("📥", "Download & Watch Online"),
    ("🔥", "Latest Movies & Web Series Daily"),
    ("🎬", "Join for More"),
    ("⚡", "Fast Direct Links"),
    ("🍿", "Popcorn Ready? Join Now"),
]


def poster_link(post_id: str) -> str:
    base = (os.environ.get("RENDER_EXTERNAL_URL")
            or os.environ.get("PUBLIC_URL")
            or f"http://localhost:{os.environ.get('PORT', '8000')}")
    return f"{base.rstrip('/')}/poster/{quote(post_id, safe='')}.jpg"


def _font(size: int, bold: bool = False):
    try:
        return ImageFont.truetype(FONT_DIR + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)
    except OSError:
        return ImageFont.load_default(size)


def _emoji(char: str, height: int = 36):
    try:
        font = ImageFont.truetype(EMOJI_FONT, 109)   # color font ka fixed size
        img = Image.new("RGBA", (160, 150), (0, 0, 0, 0))
        ImageDraw.Draw(img).text((10, 10), char, font=font, embedded_color=True)
        img = img.crop(img.getbbox())
        return img.resize((round(img.width * height / img.height), height), Image.LANCZOS)
    except Exception:
        return None


def _watermark(canvas, draw):
    emoji, line = random.choice(WATERMARKS)
    text = f"{line} • {CHANNEL}"
    font = _font(30, True)
    draw.rectangle((0, H - 56, W, H), fill=(0, 0, 0))
    draw.rectangle((0, H - 58, W, H - 56), fill=(255, 196, 60))

    icon = _emoji(emoji)
    extra = icon.width + 14 if icon else 0
    x = int((W - extra - draw.textlength(text, font=font)) / 2)
    if icon:
        canvas.paste(icon, (x, H - 46), icon)
    draw.text((x + extra, H - 28), text, font=font, fill="white", anchor="lm")


def _find(pattern: str, text: str) -> str:
    found = []
    for m in re.finditer(rf"(?i)\b(?:{pattern})(?![a-z0-9])", text):
        value = m.group(0).strip()
        if value.lower() not in (f.lower() for f in found):
            found.append(value)
    return " ".join(found)


def _page_details(soup) -> dict:
    info = {}
    for div in soup.select("div.Let"):
        key, sep, value = div.get_text(" ", strip=True).partition(":")
        if sep:
            info[key.strip().lower()] = value.strip(" .")

    for b in soup.find_all("b"):
        if b.get_text(strip=True).lower().startswith("genre"):
            span = b.find_next("span")
            a = span.find("a") if span else None
            if a:
                info["genre"] = a.get_text(strip=True).strip(" .,")
            break
    return info


def _rows(title: str, info: dict) -> list:
    language = info.get("language") or _find(
        r"dual audio|multi audio|hindi|english|tamil|telugu|malayalam|kannada|punjabi|bengali|bangla|marathi|gujarati|urdu",
        title)
    source = info.get("quality") or _find(
        r"web[- ]?dl|web[- ]?rip|blu[- ]?ray|hdrip|brrip|bdrip|dvdrip|hdtc|hdcam|camrip|predvd|hdts", title)
    resolution = _find(r"2160p|1080p|720p|480p|4k", title)
    if resolution.lower() in source.lower():
        resolution = ""

    rows = [
        ("Genre", info.get("genre")),
        ("Language", language),
        ("Quality", f"{resolution} {source}".strip()),
        ("Format", info.get("format") or _find(r"mkv|mp4|avi", title).upper()),
        ("Size", info.get("size") or _find(r"\d+(?:\.\d+)?\s*(?:gb|mb)", title)),
        ("Release", info.get("release date")),
        ("Codec", _find(r"hevc|x26[45]|h\.?26[45]", title)),
        ("Audio", _find(r"(?:aac|ddp?\+?|ac3)(?:\s*[257]\.[01])?", title)),
        ("Subtitle", _find(r"e-?subs?|hc-?esubs?|hsubs?", title)),
    ]
    return [(k, v) for k, v in rows if v]


def _fit(draw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip(" ,") + "…"


def _wrap(draw, text: str, font, width: int) -> list:
    lines, line = [], ""
    for word in text.split():
        test = f"{line} {word}".strip()
        if line and draw.textlength(test, font=font) > width:
            lines.append(line)
            line = word
        else:
            line = test
    return lines + [line]


def _render(name: str, sub: str, rows: list, poster) -> bytes:
    if poster:
        bg = ImageOps.fit(poster, (W, H)).filter(ImageFilter.GaussianBlur(28))
        canvas = Image.blend(bg, Image.new("RGB", (W, H), (8, 10, 18)), 0.72)
    else:
        canvas = Image.new("RGB", (W, H), (16, 20, 34))
    draw = ImageDraw.Draw(canvas)

    # Right side poster
    box = (440, 600)
    if poster:
        art = ImageOps.contain(poster, box, Image.LANCZOS)
        x, y = W - 40 - art.width, (H - 56 - art.height) // 2
        mask = Image.new("L", art.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, art.width - 1, art.height - 1), 22, fill=255)
        canvas.paste(art, (x, y), mask)
    else:
        draw.rounded_rectangle((800, 28, 1240, 628), 22, outline=(120, 125, 145), width=3)
        draw.text((1020, 328), "No Poster", font=_font(40, True), fill=(160, 165, 185), anchor="mm")

    # Left side details
    left, width = 56, 700
    for size in (68, 58, 48, 40):
        font = _font(size, True)
        lines = _wrap(draw, name, font, width)
        if len(lines) <= 2:
            break

    y = 52
    for line in lines[:2]:
        draw.text((left, y), _fit(draw, line, font, width), font=font, fill="white")
        y += int(size * 1.2)

    if sub:
        draw.text((left, y + 4), _fit(draw, sub, _font(30, True), width),
                  font=_font(30, True), fill=(255, 196, 60))
        y += 48
    draw.rectangle((left, y + 8, left + 120, y + 14), fill=(255, 196, 60))
    y += 38

    for key, value in rows:
        draw.text((left, y), key, font=_font(28, True), fill=(165, 175, 200))
        draw.text((left + 180, y), _fit(draw, value, _font(28), width - 180), font=_font(28), fill="white")
        y += 40

    _watermark(canvas, draw)

    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=88)
    return out.getvalue()


def make_router(session, base_url: str, clean_title) -> APIRouter:
    router = APIRouter()

    def build(post_id: str):
        page = session.get(urljoin(base_url, f"movie/{quote(post_id, safe='()[]%,+-._')}.html"), timeout=15)
        page.raise_for_status()
        soup = BeautifulSoup(page.text, "html.parser")

        heading = soup.select_one("div.Robiul b")
        if not heading:
            raise ValueError("movie title nahi mila")
        title = heading.get_text(" ", strip=True)

        poster = None
        img = soup.select_one("div.movielist img[src]")
        if img:
            try:
                r = session.get(urljoin(page.url, img["src"]), timeout=15,
                                headers={"Accept": "image/*,*/*;q=0.8"})
                r.raise_for_status()
                poster = Image.open(io.BytesIO(r.content)).convert("RGB")
            except Exception as e:
                log.warning(f"[poster] image fail: {e}")

        name, year, _ = clean_title(title)
        sub = "  •  ".join(filter(None, [
            year,
            _find(r"s\d{1,2}(?:\s*e\d{1,3})?", title).upper(),
            _find(r"part\s*\d+", title),
            _find(r"extended(?: cut)?|unrated|uncut|org", title).upper(),
        ]))
        data = _render(name, sub, _rows(title, _page_details(soup)), poster)
        return data, poster is not None

    @router.api_route("/poster/{post_id}.jpg", methods=["GET", "HEAD"])
    def poster_image(post_id: str):
        if ".." in post_id or "\\" in post_id:
            return Response(status_code=404)

        with _CACHE_LOCK:
            data = _CACHE.get(post_id)
        ok = data is not None

        if not ok:
            try:
                with _RENDER_SLOTS:
                    data, ok = build(post_id)
            except Exception as e:
                log.warning(f"[poster] fail ({post_id}): {e}")
                return Response(status_code=502)

            if ok:  # "No Poster" wali image cache nahi hoti, dobara try hoga
                with _CACHE_LOCK:
                    _CACHE[post_id] = data
                    while len(_CACHE) > CACHE_MAX:
                        _CACHE.popitem(last=False)

        return Response(data, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=86400" if ok else "no-store"})

    return router
