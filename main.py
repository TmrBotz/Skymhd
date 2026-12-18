"""
🎬  main.py — SkymoviesHD Scraper (FastAPI, Render)

Chain:
skymovieshd.free (homepage)
└── div.Fmvideo > a  → movie/XXXX.html
└── div.Robiul       → quality heading
└── a[href]          → howblogs.xyz/XXXXX
   └── gdflix.*      → instant + r2 + zfile
   └── hubcloud.*    → gamerxyt → fsl + 10gbps + pixel

Routes:
  /        → homepage ke pehle 5 posts ka JSON
  /health  → {"status": "ok"}
"""

import os
import re
import time
import asyncio
import logging
import requests
import uvicorn
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from fastapi import FastAPI
from fastapi.responses import JSONResponse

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
PORT        = int(os.environ.get("PORT", "8000"))

# ✅ Sirf naam match hoga — end me .com / .in / .dev / .foo / .co.in kuch bhi chalega
# www. aur subdomain (new1.gdflix.dev) bhi chalega
SITE_REGEX = re.compile(
    r"(^|\.)(gdflix|hubcloud)\.[a-z]{2,}(\.[a-z]{2,})?$",
    re.IGNORECASE,
)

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
    'gdflix' / 'hubcloud' return karta hai, warna None.
    TLD kuch bhi ho, farak nahi padta.
    """
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None
    m = SITE_REGEX.search(host)
    return m.group(2).lower() if m else None

# ══════════════════════════════════════════════
# 🔗  RESOLVER: howblogs.xyz
# Returns: list of allowed URLs (gdflix / hubcloud)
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
            links.append({"label": "FSL Server", "url": fsl["href"].strip()})
            log.info(f"  [hubcloud] ✓ FSL: {fsl['href'][:60]}")

        # ── 10Gbps: btn-danger
        danger = soup2.find("a", class_=lambda c: c and "btn-danger" in c)
        if danger and danger.get("href") and danger["href"].startswith("http"):
            links.append({"label": "10Gbps Server", "url": danger["href"].strip()})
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
            links.append({"label": "PixelServer", "url": pxl_real})
            log.info(f"  [hubcloud] ✓ Pixel (JS): {pxl_real[:60]}")
        else:
            # Fallback: id="pxl-1" ka static href
            pxl_tag = soup2.find("a", id="pxl-1")
            if pxl_tag and pxl_tag.get("href") and pxl_tag["href"].startswith("http"):
                links.append({"label": "PixelServer", "url": pxl_tag["href"].strip()})
                log.info(f"  [hubcloud] ✓ Pixel (fallback): {pxl_tag['href'][:60]}")

    except Exception as e:
        log.warning(f"  [hubcloud] Step2 error: {e}")

    return links

# ══════════════════════════════════════════════
# 🔗  RESOLVER: gdflix
# gdflix.*/file/XXX
#   → instant   [btn-danger]
#   → r2.dev    [btn-outline-success]
#   → /zfile/   [btn-secondary] — usi domain se urljoin
# Returns: [{"label": str, "url": str}, ...]
# ══════════════════════════════════════════════

def _resolve_gdflix(url: str) -> list:
    log.info(f"  [gdflix] Resolving: {url}")
    links = []

    try:
        resp = SESSION.get(url, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # ── Instant 10GBPS: btn-danger
        danger = soup.find("a", class_=lambda c: c and "btn-danger" in c)
        if danger and danger.get("href"):
            href = danger["href"].strip()
            if href.startswith("http"):
                links.append({"label": "Instant 10GBPS", "url": href})
                log.info(f"  [gdflix] ✓ Instant: {href[:60]}")

        # ── Cloud R2: btn-outline-success
        r2 = soup.find("a", class_=lambda c: c and "btn-outline-success" in c)
        if r2 and r2.get("href"):
            href = r2["href"].strip()
            if href.startswith("http"):
                links.append({"label": "Cloud R2", "url": href})
                log.info(f"  [gdflix] ✓ R2: {href[:60]}")

        # ── ZipDisk: btn-secondary → /zfile/... (relative)
        secondary = soup.find("a", class_=lambda c: c and "btn-secondary" in c)
        if secondary and secondary.get("href"):
            href = secondary["href"].strip()
            full = urljoin(url, href)
            links.append({"label": "ZipDisk", "url": full})
            log.info(f"  [gdflix] ✓ ZipDisk: {full[:60]}")

    except Exception as e:
        log.warning(f"  [gdflix] Error: {e}")

    return links

# ══════════════════════════════════════════════
# 🔀  SMART RESOLVER — naam detect karke route karo
# ══════════════════════════════════════════════

def _resolve_final(url: str) -> list:
    site = _site_name(url)

    if site == "hubcloud":
        return _resolve_hubcloud(url)
    elif site == "gdflix":
        return _resolve_gdflix(url)
    else:
        log.warning(f"  [resolver] Unknown domain, skip: {url}")
        return []


def _resolve_howblogs_full(url: str) -> list:
    allowed_urls = _resolve_howblogs(url)
    all_links = []
    for au in allowed_urls:
        all_links.extend(_resolve_final(au))
        time.sleep(1)
    return all_links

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
# 🕷️  MOVIE PAGE SCRAPE
# ══════════════════════════════════════════════

def scrape_download_links(movie_url: str) -> list:
    """
    Returns: [{"quality": str, "links": [{"label": str, "url": str}, ...]}, ...]
    """
    log.info(f"[{SOURCE_NAME}] Scraping: {movie_url}")
    result = []

    resp = SESSION.get(movie_url, timeout=15)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    robiul_divs = soup.find_all("div", class_="Robiul")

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

        if not howblogs_urls:
            continue

        all_links = []
        seen_urls = set()
        for hb_url in howblogs_urls:
            for lnk in _resolve_howblogs_full(hb_url):
                if lnk["url"] not in seen_urls:
                    seen_urls.add(lnk["url"])
                    all_links.append(lnk)
            time.sleep(1)

        if all_links:
            result.append({"quality": quality, "links": all_links})
            log.info(f"[{SOURCE_NAME}] ✓ {quality} — {len(all_links)} links")
        else:
            log.info(f"[{SOURCE_NAME}] ⛔ {quality} — koi link nahi mila, skip")

    return result

# ══════════════════════════════════════════════
# 🎯  BUILD RESPONSE (sequential, ek-ek post)
# ══════════════════════════════════════════════

def build_data() -> dict:
    posts = fetch_latest_posts()
    out = []

    for post in posts:
        item = {
            "post_id":   post["post_id"],
            "title":     post["title"],
            "url":       post["url"],
            "qualities": [],
        }
        try:
            item["qualities"] = scrape_download_links(post["url"])
        except Exception as e:
            log.error(f"[{SOURCE_NAME}] Post fail ({post['post_id']}): {e}")
            item["error"] = str(e)

        out.append(item)
        time.sleep(1)

    return {"success": True, "count": len(out), "posts": out}

# ══════════════════════════════════════════════
# 🚀  FASTAPI SERVER
# ══════════════════════════════════════════════

app = FastAPI(title=SOURCE_NAME)


@app.get("/")
async def root():
    try:
        data = await asyncio.to_thread(build_data)
        return JSONResponse(data)
    except Exception as e:
        log.error(f"[{SOURCE_NAME}] Homepage error: {e}", exc_info=True)
        return JSONResponse(
            {"success": False, "error": str(e), "count": 0, "posts": []},
            status_code=502,
        )


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
