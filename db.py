"""MongoDB: posts, queue, settings."""
import os
from pymongo import MongoClient

if not os.environ.get("MONGO_URI"):
    raise RuntimeError("MONGO_URI env set nahi hai")

db = MongoClient(os.environ["MONGO_URI"], serverSelectionTimeoutMS=8000)[os.environ.get("MONGO_DB", "skyhub")]
posts, queue, settings = db["posts"], db["queue"], db["settings"]

FIELDS = "Genre,Language,Quality,Format,Size,Release,Codec,Audio,Subtitle"
THEME = {
    "bg": "#080a12", "title": "#ffffff", "label": "#a5afc8", "value": "#ffffff",
    "accent": "#ffc43c", "strip": "#000000", "layout": "right", "blur": 28, "dark": 72,
    "radius": 22, "border": 0, "title_size": 68, "row_size": 28, "fields": FIELDS,
    "wm_on": True, "channel": "@SkyHub4u", "logo": "", "logo_pos": "top-right", "logo_size": 90,
    "lines": "📥|Download & Watch Online\n🔥|Latest Movies & Web Series Daily\n🎬|Join for More\n"
             "⚡|Fast Direct Links\n🍿|Popcorn Ready? Join Now",
}
DEFAULTS = {
    "base_url": os.environ.get("SKYMOVIESHD_URL", "https://skymovieshd.free/"),
    "post_limit": 5, "version": 1, "last_call": "",
    "demo": {
        "post_id": "demo-post", "title": "Demo Post - No New Post",
        "thumbnail": "https://placehold.co/1280x720/png?text=No+New+Post",
        "mp4_url": "https://www.w3schools.com/html/mov_bbb.mp4",
        "page_url": "https://example.com/demo-post",
    },
}


def get_settings() -> dict:
    s = {**DEFAULTS, **(settings.find_one({"_id": "main"}) or {})}
    s["theme"] = {**THEME, **s.get("theme", {})}
    return s


def save_settings(values: dict):
    settings.update_one({"_id": "main"}, {"$set": values}, upsert=True)
