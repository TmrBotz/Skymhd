"""
🎬  main.py — SkymoviesHD Scraper (FastAPI, Render)

Chain:
skymovieshd.free (homepage)
└── div.Fmvideo > a  → movie/XXXX.html
└── div.Robiul       → quality heading
└── a[href]          → howblogs.xyz/XXXXX
   └── hubcloud.*    → gamerxyt → fsl + 10gbps + pixel

Har post ka sirf 1 link: priority FSL → 10Gbps → Pixel
Thumbnail: /poster/<post_id>.jpg (details + poster, movie page se).
Refresh par sirf NEW posts; koi naya na ho to 1 demo post.

Env vars:
  TMDB_API_KEY  → TMDB v3 API key
  SKYMOVIESHD_URL (optional)
  PORT (optional)

Routes:
  /        → sirf naye posts ka JSON
  /health  → {"status": "ok"}
"""

import os
import re
import time
import asyncio
import logging
import difflib
import threading
import requests
import uvicorn
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from poster import make_router, poster_link

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("skymovieshd")

# ══════════════════════════════════════════════
# ⚙️  CONFIG
# ══════════════════════════════════════════════

SOURCE_NAME = "SkymoviesHD"
BASE_URL    = os.environ.get("SKYMOVIESHD_URL", "https://skymovieshd.free/")
POST_LIMIT  = 5

# ✅ Sabhi posts me same default thumbnail (placeholder)
DEFAULT_THUMBNAIL = "https://placehold.co/300x450/png?text=No+Thumbnail"
PORT        = int(os.environ.get("PORT", "8000"))

# ✅ TMDB config
TMDB_API_KEY    = os.environ.get("TMDB_API_KEY", "").strip()
TMDB_API_BASE   = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w780"   # landscape backdrop
TMDB_MIN_SCORE  = 0.6                                  # title similarity threshold

# ✅ Link priority — chhota number = pehle
PRIORITY = {"fsl": 0, "10gbps": 1, "pixel": 2}

# ✅ Sirf hubcloud — naam match hoga — end me .com / .in / .dev / .foo / .co.in kuch bhi chalega
# www. aur subdomain bhi chalega
SITE_REGEX = re.compile(
    r"(^|\.)(hubcloud)\.[a-z]{2,}(\.[a-z]{2,})?$",
    re.IGNORECASE,
)

# ✅ Memory state — pehle bheje gaye post_id + TMDB cache
SEEN_IDS = set()

# ✅ Koi naya post na ho tab ye jayega
DEMO_POST = {
    "post_id":   "demo-post",
    "title":     "Demo Post - No New Post",
    "thumbnail": "https://placehold.co/1280x720/png?text=No+New+Post",
    "mp4_url":   "https://www.w3schools.com/html/mov_bbb.mp4",
    "page_url":  "https://example.com/demo-post",
}
TMDB_CACHE = {}
BUILD_LOCK = threading.Lock()   # do refresh ek saath aaye to duplicate na ho

# ══════════════════════════════════════════════
# 🌐  HTTP SESSION
# ══════════════════════════════════════════════

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

# ══════════════════════════════════════════════
# 🔍  DOMAIN HELPERS
# ══════════════════════════════════════════════

def _site_name(url: str):
    """
    'hubcloud' return karta hai, warna None.
    TLD kuch bhi ho, farak nahi padta.
    """
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None
    m = SITE_REGEX.search(host)
    return m.group(2).lower() if m else None

# ══════════════════════════════════════════════
# 🧹  TITLE CLEANING
# "Movie Name (2024) Hindi 1080p WEB-DL ESub" → ("Movie Name", "2024", False)
# "Show Name S02 Complete Hindi"              → ("Show Name", None, True)
# ══════════════════════════════════════════════

_SERIES_RE = re.compile(
    r"(?i)\bS\d{1,2}(?:\s*E\d{1,3})?\b|\bseasons?\b|\bepisodes?\b|\bE\d{1,3}\b"
    r"|\bcomplete\b|\bweb[\s\-]?series\b"
)

_PAREN_YEAR_RE = re.compile(r"[(\[]\s*((?:19|20)\d{2})\s*[)\]]")
_BARE_YEAR_RE  = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")

_JUNK_RE = re.compile(
    r"""(?ix)
    (?:^|[\s(\[\-|])
    (
        s\d{1,2}(?:\s*e\d{1,3})?
      | seasons? | episodes? | e\d{1,3}
      | complete | web[\s\-]?series
      | 480p | 720p | 1080p | 2160p | 4k | hevc | x26[45] | h\.?26[45]
      | hindi | dual\s*audio | multi\s*audio | dubbed | english | tamil | telugu
      | malayalam | kannada | punjabi | bengali | bangla | marathi | gujarati | urdu
      | web[\s\-]?dl | web[\s\-]?rip | blu[\s\-]?ray | bdrip | brrip | hdrip
      | dvdrip | hdtc | hdcam | camrip | cam | predvd | hdts
      | esubs? | hc | download | full\s*movie | org | uncut | unrated
      | \d+(?:\.\d+)?\s*(?:gb|mb)
    )
    (?=$|[\s)\]\-|.,])
    """
)


def _clean_title(raw: str):
    """Returns: (clean_title, year ya None, is_series bool)"""
    raw = (raw or "").strip()
    is_series = bool(_SERIES_RE.search(raw))

    # Shuru ka "Download" hata do
    text = re.sub(r"(?i)^\s*download\s+", "", raw)

    cut = len(text)
    year = None

    # Junk words — sabse pehla jo mile (position 0 ko skip)
    for m in _JUNK_RE.finditer(text):
        if m.start(1) > 0:
            cut = min(cut, m.start(1))
            break

    # Year: pehle (2024) / [2024] dhundo, warna bare 2024
    pm = None
    for m in _PAREN_YEAR_RE.finditer(text):
        if m.start() > 0:
            pm = m
            break
    if pm:
        year = pm.group(1)
        cut = min(cut, pm.start())
    else:
        for m in _BARE_YEAR_RE.finditer(text):
            if m.start(1) > 0:
                year = m.group(1)
                cut = min(cut, m.start(1))
                break

    title = text[:cut]
    title = re.sub(r"[^\w\s'&:\-]", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" -:")

    # Agar sab kat gaya to raw ka simple version use karo
    if not title:
        title = re.sub(r"\s+", " ", re.sub(r"[^\w\s'&:\-]", " ", text)).strip()

    return title, year, is_series

# ══════════════════════════════════════════════
# 🎞️  TMDB — landscape backdrop thumbnail
# ══════════════════════════════════════════════

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _tmdb_get(path: str, params: dict) -> list:
    """TMDB call. Error par exception raise hota hai."""
    p = {"api_key": TMDB_API_KEY, "include_adult": "false", "language": "en-US"}
    p.update(params)
    r = requests.get(f"{TMDB_API_BASE}{path}", params=p, timeout=10)
    r.raise_for_status()
    return r.json().get("results", []) or []


def _pick_backdrop(results: list, title: str):
    """Best similar title wala result jiska backdrop ho. Weak match → None."""
    target = _norm(title)
    best_score, best_pop, best_path = 0.0, 0.0, None

    for item in results:
        if item.get("media_type") not in (None, "movie", "tv"):
            continue
        path = item.get("backdrop_path")
        if not path:
            continue

        names = [item.get("title"), item.get("original_title"),
                 item.get("name"), item.get("original_name")]
        score = max(
            (difflib.SequenceMatcher(None, target, _norm(n)).ratio() for n in names if n),
            default=0.0,
        )
        pop = float(item.get("popularity") or 0)

        if (score, pop) > (best_score, best_pop):
            best_score, best_pop, best_path = score, pop, path

    if best_path and best_score >= TMDB_MIN_SCORE:
        return best_path
    return None


def _tmdb_search_backdrop(title: str, year, is_series: bool):
    """Returns backdrop_path ya None. Network error par raise."""
    path = None

    if is_series:
        params = {"query": title}
        if year:
            params["first_air_date_year"] = year
        path = _pick_backdrop(_tmdb_get("/search/tv", params), title)
        if not path and year:
            path = _pick_backdrop(_tmdb_get("/search/tv", {"query": title}), title)
    else:
        params = {"query": title}
        if year:
            params["year"] = year
        path = _pick_backdrop(_tmdb_get("/search/movie", params), title)
        if not path and year:
            path = _pick_backdrop(_tmdb_get("/search/movie", {"query": title}), title)

    if not path:
        path = _pick_backdrop(_tmdb_get("/search/multi", {"query": title}), title)

    return path


def get_thumbnail(raw_title: str) -> str:
    """Kabhi raise nahi karta. Fail → DEFAULT_THUMBNAIL."""
    try:
        if not TMDB_API_KEY:
            log.warning(f"[{SOURCE_NAME}] TMDB_API_KEY set nahi hai, default thumbnail")
            return DEFAULT_THUMBNAIL

        title, year, is_series = _clean_title(raw_title)
        if not title:
            return DEFAULT_THUMBNAIL

        key = (title.lower(), year, is_series)
        if key in TMDB_CACHE:
            return TMDB_CACHE[key]

        log.info(f"[TMDB] '{raw_title[:50]}' → '{title}' | {year} | {'series' if is_series else 'movie'}")
        path = _tmdb_search_backdrop(title, year, is_series)
        thumb = f"{TMDB_IMAGE_BASE}{path}" if path else DEFAULT_THUMBNAIL

        # Sirf successful lookup cache hoga (network error cache nahi hota)
        TMDB_CACHE[key] = thumb
        log.info(f"[TMDB] {'✓ ' + thumb if path else '✗ no match, default'}")
        return thumb

    except Exception as e:
        log.warning(f"[TMDB] Error: {e}")
        return DEFAULT_THUMBNAIL

# ══════════════════════════════════════════════
# 🔗  RESOLVER: howblogs.xyz
# Returns: list of allowed URLs (hubcloud)
# ══════════════════════════════════════════════

def _resolve_howblogs(url: str) -> list:
    log.info(f"  [howblogs] Resolving: {url}")
    links = []
    try:
        resp = SESSION.get(url, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        for a in soup.find_all("a", href=True, rel=True):
            href = a["href"].strip()
            if not (href.startswith("http") and "howblogs" not in href):
                continue
            if not _site_name(href):
                log.debug(f"  [howblogs] ⛔ Skipped: {href[:60]}")
                continue
            links.append(href)
            log.info(f"  [howblogs] ✓ {href[:60]}")

    except Exception as e:
        log.warning(f"  [howblogs] Error: {e}")

    return links

# ══════════════════════════════════════════════
# 🔗  RESOLVER: hubcloud
# hubcloud.*/drive/XXX
#   → gamerxyt.com/hubcloud.php?...
#     → fsl      [id="fsl"]
#     → 10gbps   [btn-danger]
#     → pixel    [id="pxl-1", JS override]
# Returns: [{"label": str, "url": str}, ...]
# ══════════════════════════════════════════════

def _resolve_hubcloud(url: str) -> list:
    log.info(f"  [hubcloud] Resolving: {url}")
    links = []

    # Step 1: hubcloud page → id="download" href → gamerxyt URL
    try:
        resp = SESSION.get(url, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        dl_tag = soup.find("a", id="download")
        if not dl_tag or not dl_tag.get("href"):
            log.warning(f"  [hubcloud] id=download nahi mila: {url}")
            return []

        gamerxyt_url = dl_tag["href"].strip()
        log.info(f"  [hubcloud] gamerxyt URL: {gamerxyt_url[:80]}")

    except Exception as e:
        log.warning(f"  [hubcloud] Step1 error: {e}")
        return []

    time.sleep(1)

    # Step 2: gamerxyt page → 3 links extract karo
    try:
        resp2 = SESSION.get(gamerxyt_url, timeout=15)
        resp2.raise_for_status()
        soup2 = BeautifulSoup(resp2.text, "html.parser")

        # ── FSL Server: id="fsl"
        fsl = soup2.find("a", id="fsl")
        if fsl and fsl.get("href") and fsl["href"].startswith("http"):
            links.append({"server": "fsl", "label": "FSL Server", "url": fsl["href"].strip()})
            log.info(f"  [hubcloud] ✓ FSL: {fsl['href'][:60]}")

        # ── 10Gbps: btn-danger
        danger = soup2.find("a", class_=lambda c: c and "btn-danger" in c)
        if danger and danger.get("href") and danger["href"].startswith("http"):
            links.append({"server": "10gbps", "label": "10Gbps Server", "url": danger["href"].strip()})
            log.info(f"  [hubcloud] ✓ 10Gbps: {danger['href'][:60]}")

        # ── PixelServer: JS se override hota hai
        # JS: var pxl = "https://pixeldrain.dev/u/XXXX";
        pxl_real = None
        for sc in soup2.find_all("script"):
            sc_text = sc.get_text()
            match = re.search(r'var\s+pxl\s*=\s*["\']([^"\']+)["\']', sc_text)
            if match:
                pxl_real = match.group(1).strip()
                break

        if pxl_real and pxl_real.startswith("http"):
            links.append({"server": "pixel", "label": "PixelServer", "url": pxl_real})
            log.info(f"  [hubcloud] ✓ Pixel (JS): {pxl_real[:60]}")
        else:
            # Fallback: id="pxl-1" ka static href
            pxl_tag = soup2.find("a", id="pxl-1")
            if pxl_tag and pxl_tag.get("href") and pxl_tag["href"].startswith("http"):
                links.append({"server": "pixel", "label": "PixelServer", "url": pxl_tag["href"].strip()})
                log.info(f"  [hubcloud] ✓ Pixel (fallback): {pxl_tag['href'][:60]}")

    except Exception as e:
        log.warning(f"  [hubcloud] Step2 error: {e}")

    return links

# ══════════════════════════════════════════════
# 🔀  SMART RESOLVER — naam detect karke route karo
# ══════════════════════════════════════════════

def _resolve_final(url: str) -> list:
    site = _site_name(url)

    if site == "hubcloud":
        return _resolve_hubcloud(url)
    else:
        log.warning(f"  [resolver] Unknown domain, skip: {url}")
        return []


# ══════════════════════════════════════════════
# 📡  HOMEPAGE SCRAPE
# ══════════════════════════════════════════════

def fetch_latest_posts(limit: int = POST_LIMIT) -> list:
    """Raises on homepage failure."""
    log.info(f"[{SOURCE_NAME}] Homepage scrape: {BASE_URL}")
    posts = []

    resp = SESSION.get(BASE_URL, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    seen_ids = set()
    for div in soup.find_all("div", class_="Fmvideo"):
        a = div.find("a", href=True)
        if not a:
            continue
        href = a["href"].strip()
        if not href or "movie/" not in href:
            continue

        post_id = href.split("movie/")[-1].replace(".html", "").strip()
        if not post_id or post_id in seen_ids:
            continue
        seen_ids.add(post_id)

        posts.append({
            "post_id": post_id,
            "title":   a.get_text(strip=True),
            "url":     urljoin(BASE_URL, href),
        })

        if len(posts) >= limit:
            break

    log.info(f"[{SOURCE_NAME}] {len(posts)} posts mile")
    return posts

# ══════════════════════════════════════════════
# 🕷️  MOVIE PAGE SCRAPE — sirf 1 best link
# Priority: FSL → 10Gbps → Pixel
# FSL milte hi baaki resolve karna band
# ══════════════════════════════════════════════

def _pick_best(links: list):
    """links me se priority wala ek link return karo."""
    valid = [l for l in links if l.get("server") in PRIORITY]
    if not valid:
        return None
    return min(valid, key=lambda l: PRIORITY[l["server"]])


def find_best_link(movie_url: str):
    """
    Returns: {"server", "label", "url"} ya None
    """
    log.info(f"[{SOURCE_NAME}] Scraping: {movie_url}")

    resp = SESSION.get(movie_url, timeout=15)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    robiul_divs = soup.find_all("div", class_="Robiul")

    best = None
    tried = set()

    for robiul in robiul_divs:
        quality = robiul.get_text(strip=True)
        if not any(k in quality.lower() for k in ["download", "mb", "gb", "480", "720", "1080", "hevc"]):
            continue

        howblogs_urls = []
        sibling = robiul.find_next_sibling()
        while sibling:
            if sibling.name == "div" and "Robiul" in sibling.get("class", []):
                break
            if sibling.name in ["div", "center"]:
                for a in sibling.find_all("a", href=True):
                    href = a["href"].strip()
                    if "howblogs.xyz" in href and href.startswith("http") and href not in howblogs_urls:
                        howblogs_urls.append(href)
            sibling = sibling.find_next_sibling()

        for hb_url in howblogs_urls:
            for au in _resolve_howblogs(hb_url):
                if au in tried:
                    continue
                tried.add(au)

                cand = _pick_best(_resolve_final(au))
                if cand and (best is None or PRIORITY[cand["server"]] < PRIORITY[best["server"]]):
                    best = cand

                if best and best["server"] == "fsl":
                    log.info(f"[{SOURCE_NAME}] ✓ FSL mil gaya, baaki skip")
                    return best

                time.sleep(1)
            time.sleep(1)

    return best

# ══════════════════════════════════════════════
# 🎯  BUILD RESPONSE (sequential, ek-ek post)
# Sirf NEW posts — purane skip; kuch naya nahi to demo
# ══════════════════════════════════════════════

def build_data() -> dict:
    with BUILD_LOCK:
        posts = fetch_latest_posts()
        new_posts = [p for p in posts if p["post_id"] not in SEEN_IDS]
        log.info(f"[{SOURCE_NAME}] {len(new_posts)} new / {len(posts)} total")

        out = []

        for post in new_posts:
            mp4_url = None
            try:
                best = find_best_link(post["url"])
                if best:
                    mp4_url = best["url"]
            except Exception as e:
                log.error(f"[{SOURCE_NAME}] Post fail ({post['post_id']}): {e}")

            # Link mila tabhi "seen" — warna agli refresh par dobara try hoga
            if mp4_url:
                SEEN_IDS.add(post["post_id"])
            time.sleep(1)

            out.append({
                "post_id":   post["post_id"],
                "title":     post["title"],
                "thumbnail": poster_link(post["post_id"]),
                "mp4_url":   mp4_url,
                "page_url":  post["url"],
            })

        return {"success": True, "posts": out or [DEMO_POST]}

# ══════════════════════════════════════════════
# 🚀  FASTAPI SERVER
# ══════════════════════════════════════════════

app = FastAPI(title=SOURCE_NAME)
app.include_router(make_router(SESSION, BASE_URL, _clean_title))


@app.get("/")
async def root():
    try:
        data = await asyncio.to_thread(build_data)
        return JSONResponse(data)
    except Exception as e:
        log.error(f"[{SOURCE_NAME}] Homepage error: {e}", exc_info=True)
        return JSONResponse(
            {"success": False, "posts": []},
            status_code=502,
        )


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
