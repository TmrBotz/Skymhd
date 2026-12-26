"""Admin panel: /admin (password = ADMIN_PASSWORD env)."""
import base64
import io
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from PIL import Image, ImageDraw

from db import posts, queue, get_settings, save_settings, THEME
from poster import render

basic = HTTPBasic()


def auth(cred: HTTPBasicCredentials = Depends(basic)):
    password = os.environ.get("ADMIN_PASSWORD")
    if not password:
        raise HTTPException(503, "ADMIN_PASSWORD env set nahi hai")
    if not secrets.compare_digest(cred.password.encode(), password.encode()):
        raise HTTPException(401, "Galat password", {"WWW-Authenticate": "Basic"})


def _post_id(url: str) -> str:
    path = unquote(urlparse(url.strip()).path)
    m = re.fullmatch(r"/movie/([^/\\]+)\.html", path)
    if not m or ".." in m.group(1):
        raise HTTPException(400, f"Galat post URL: {url}")
    return m.group(1)


def _add_queue(ids: list):
    ids = list(dict.fromkeys(ids))
    waiting = {q["_id"] for q in queue.find()}
    if len(waiting | set(ids)) > 5:
        raise HTTPException(400, f"Queue me max 5 post. Abhi {len(waiting)} hain")
    for i, post_id in enumerate(ids):
        queue.update_one({"_id": post_id}, {"$set": {"added": time.time() + i / 1000}}, upsert=True)


def _clean_theme(raw: dict) -> dict:
    limits = {"blur": (0, 60), "dark": (0, 95), "radius": (0, 80), "border": (0, 12),
              "title_size": (40, 90), "row_size": (18, 36), "logo_size": (30, 200)}
    t = {k: raw.get(k, v) for k, v in THEME.items()}
    try:
        for k, (lo, hi) in limits.items():
            t[k] = max(lo, min(hi, int(t[k])))
    except (TypeError, ValueError):
        raise HTTPException(400, "Number galat hai")
    for k in ("bg", "title", "label", "value", "accent", "strip"):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(t[k])):
            raise HTTPException(400, f"Color galat hai: {k}")
    t["wm_on"] = bool(t["wm_on"])
    t["layout"] = "left" if t["layout"] == "left" else "right"
    if t["logo_pos"] not in ("top-left", "top-right", "bottom-left", "bottom-right"):
        t["logo_pos"] = "top-right"
    for k in ("fields", "channel", "lines", "logo"):
        t[k] = str(t[k])
    if len(t["logo"]) > 500_000 or (t["logo"] and not t["logo"].startswith("data:image/")):
        raise HTTPException(400, "Logo image 350KB se chhoti honi chahiye")
    return t


def make_admin_router(test_homepage) -> APIRouter:
    router = APIRouter(dependencies=[Depends(auth)])

    @router.get("/admin", response_class=HTMLResponse)
    def page():
        return (Path(__file__).parent / "admin.html").read_text(encoding="utf-8")

    @router.get("/admin/api/data")
    def data(q: str = "", status: str = ""):
        query = {}
        if q:
            query["title"] = {"$regex": re.escape(q), "$options": "i"}
        if status in ("sent", "failed"):
            query["status"] = status
        return {
            "stats": {"total": posts.count_documents({}),
                      "sent": posts.count_documents({"status": "sent"}),
                      "failed": posts.count_documents({"status": "failed"}),
                      "queue": queue.count_documents({})},
            "posts": list(posts.find(query).sort("updated", -1).limit(60)),
            "queue": [x["_id"] for x in queue.find().sort("added", 1)],
            "settings": get_settings(),
            "default_theme": THEME,
        }

    # X-Admin header zaruri: dusri website se ye request nahi bhej sakti (CSRF)
    @router.post("/admin/api/action")
    def action(body: dict = Body(...), x_admin: str = Header(None)):
        if not x_admin:
            raise HTTPException(403, "Forbidden")
        do = body.get("do")
        version = get_settings()["version"] + 1

        if do == "queue_urls":
            urls = [u for u in str(body.get("urls", "")).split() if u]
            if not 1 <= len(urls) <= 5:
                raise HTTPException(400, "1 se 5 URL do")
            _add_queue([_post_id(u) for u in urls])
        elif do == "requeue":
            _add_queue([str(body["id"])])
        elif do == "unqueue":
            queue.delete_one({"_id": str(body["id"])})
        elif do == "delete":
            posts.delete_one({"_id": str(body["id"])})
        elif do == "site":
            url = str(body.get("base_url", "")).strip().rstrip("/") + "/"
            if urlparse(url).scheme != "https" or not urlparse(url).netloc:
                raise HTTPException(400, "https:// wala URL do")
            try:
                found = test_homepage(url)
            except Exception as e:
                raise HTTPException(400, f"URL fail: {e}")
            if not found:
                raise HTTPException(400, "Is URL par koi post nahi mila")
            if body.get("test"):
                return {"ok": True, "message": f"{found} posts mile"}
            try:
                limit = max(1, min(20, int(body.get("post_limit", 5))))
            except ValueError:
                raise HTTPException(400, "Limit number honi chahiye")
            save_settings({"base_url": url, "post_limit": limit, "version": version})
        elif do == "demo":
            demo = {k: str(body.get(k, "")).strip()
                    for k in ("post_id", "title", "thumbnail", "mp4_url", "page_url")}
            if not all(demo.values()):
                raise HTTPException(400, "Sab field bharo")
            save_settings({"demo": demo})
        elif do == "theme":
            save_settings({"theme": _clean_theme(body.get("theme", {})), "version": version})
        else:
            raise HTTPException(400, "Unknown action")
        return {"ok": True, "message": "Ho gaya"}

    @router.post("/admin/api/preview")
    def preview(body: dict = Body(...), x_admin: str = Header(None)):
        if not x_admin:
            raise HTTPException(403, "Forbidden")
        art = Image.new("RGB", (400, 600), (150, 60, 40))
        ImageDraw.Draw(art).text((160, 295), "SAMPLE POSTER", fill="white")
        rows = list({"Genre": "Action, Drama", "Language": "Hindi", "Quality": "1080p HDRip",
                     "Format": "MKV", "Size": "2.1GB", "Release": "2 October 2026", "Codec": "x264",
                     "Audio": "AAC 5.1", "Subtitle": "ESubs"}.items())
        image = render("Sample Movie Title", "2026  •  EXTENDED CUT", rows, art,
                       _clean_theme(body.get("theme", {})))
        return Response(image, media_type="image/jpeg")

    return router
