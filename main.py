from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
import httpx
import asyncio
from datetime import datetime
import re

app = FastAPI(title="ASO Competitor Scraper")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "application/json",
}


async def search_itunes(keyword: str, limit: int = 50) -> list:
    """Search via iTunes Search API"""
    url = "https://itunes.apple.com/search"
    params = {
        "term": keyword,
        "country": "us",
        "media": "software",
        "limit": limit,
        "entity": "software",
        "lang": "en_us",
    }
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, params=params, headers=HEADERS)
        resp.raise_for_status()
        data = resp.json()
        return data.get("results", [])


async def get_app_details(app_id: int) -> dict:
    """Get detailed info for a single app via iTunes Lookup"""
    url = f"https://itunes.apple.com/lookup"
    params = {"id": app_id, "country": "us", "entity": "software"}
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url, params=params, headers=HEADERS)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        return results[0] if results else {}


async def scrape_store_search(keyword: str) -> list:
    """Scrape App Store search page directly to find MORE apps including new ones"""
    encoded = keyword.replace(" ", "+")
    url = f"https://search.itunes.apple.com/WebObjects/MZStore.woa/wa/search?clientApplication=Software&media=software&term={encoded}"

    store_headers = {
        **HEADERS,
        "X-Apple-Store-Front": "143441-1,29",
        "X-Apple-Tz": "-18000",
    }

    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        try:
            resp = await client.get(url, headers=store_headers)
            if resp.status_code == 200:
                data = resp.json()
                results = []
                # Parse bubbles/results from store response
                for bubble in data.get("bubbles", []):
                    for result in bubble.get("results", []):
                        app_id = result.get("id")
                        if app_id:
                            results.append({"trackId": app_id, "trackName": result.get("name", ""), "artistName": result.get("artistName", "")})
                return results
        except Exception:
            pass
    return []


def normalize_app(raw: dict) -> dict:
    """Normalize app data to consistent format"""
    return {
        "trackId": raw.get("trackId"),
        "trackName": raw.get("trackName", ""),
        "artistName": raw.get("artistName", ""),
        "artworkUrl100": raw.get("artworkUrl100", ""),
        "releaseDate": raw.get("releaseDate", ""),
        "currentVersionReleaseDate": raw.get("currentVersionReleaseDate", ""),
        "version": raw.get("version", ""),
        "userRatingCount": raw.get("userRatingCount", 0),
        "averageUserRating": raw.get("averageUserRating", 0),
        "primaryGenreName": raw.get("primaryGenreName", "Finance"),
        "formattedPrice": raw.get("formattedPrice", "Free"),
        "description": raw.get("description", "")[:300] if raw.get("description") else "",
        "trackViewUrl": raw.get("trackViewUrl", ""),
        "bundleId": raw.get("bundleId", ""),
        "minimumOsVersion": raw.get("minimumOsVersion", ""),
        "fileSizeBytes": raw.get("fileSizeBytes", ""),
    }


@app.get("/")
async def root():
    return {"status": "ok", "message": "ASO Competitor Scraper is running"}


@app.get("/search")
async def search(
    keyword: str = Query(..., description="Search keyword"),
    limit: int = Query(50, ge=1, le=200),
):
    """
    Search App Store for competitor apps.
    Returns apps sorted by release date (newest first).
    """
    # Run iTunes search
    raw_results = await search_itunes(keyword, limit)

    # Normalize
    apps = [normalize_app(r) for r in raw_results]

    # Sort by release date newest first
    def parse_date(app):
        try:
            return datetime.fromisoformat(app["releaseDate"].replace("Z", "+00:00"))
        except Exception:
            return datetime.min

    apps.sort(key=parse_date, reverse=True)

    return {
        "keyword": keyword,
        "total": len(apps),
        "apps": apps,
    }


@app.get("/search/multi")
async def search_multi(
    keywords: str = Query(..., description="Comma-separated keywords"),
    limit: int = Query(25, ge=1, le=50),
):
    """
    Search multiple keywords at once and deduplicate results.
    Great for broad competitor discovery.
    """
    kw_list = [k.strip() for k in keywords.split(",") if k.strip()][:6]  # max 6 keywords

    tasks = [search_itunes(kw, limit) for kw in kw_list]
    all_results = await asyncio.gather(*tasks, return_exceptions=True)

    seen_ids = set()
    merged = []
    for results in all_results:
        if isinstance(results, Exception):
            continue
        for r in results:
            tid = r.get("trackId")
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                merged.append(normalize_app(r))

    # Sort by release date
    def parse_date(app):
        try:
            return datetime.fromisoformat(app["releaseDate"].replace("Z", "+00:00"))
        except Exception:
            return datetime.min

    merged.sort(key=parse_date, reverse=True)

    return {
        "keywords": kw_list,
        "total": len(merged),
        "apps": merged,
    }


@app.get("/app/{app_id}")
async def get_app(app_id: int):
    """Get detailed info for a specific app"""
    details = await get_app_details(app_id)
    if not details:
        return {"error": "App not found"}
    return normalize_app(details)


@app.get("/new")
async def get_new_apps(
    keywords: str = Query("payday loan,cash advance,instant loan,micro loan", description="Comma-separated keywords"),
    days: int = Query(90, description="Max age in days"),
):
    """
    Find newly released apps across multiple keywords.
    Filters to only apps released within the last N days.
    """
    kw_list = [k.strip() for k in keywords.split(",") if k.strip()][:6]

    tasks = [search_itunes(kw, 50) for kw in kw_list]
    all_results = await asyncio.gather(*tasks, return_exceptions=True)

    seen_ids = set()
    new_apps = []
    cutoff = datetime.now().timestamp() - days * 86400

    for results in all_results:
        if isinstance(results, Exception):
            continue
        for r in results:
            tid = r.get("trackId")
            if not tid or tid in seen_ids:
                continue
            seen_ids.add(tid)
            app = normalize_app(r)
            try:
                release_ts = datetime.fromisoformat(app["releaseDate"].replace("Z", "+00:00")).timestamp()
                if release_ts >= cutoff:
                    new_apps.append(app)
            except Exception:
                pass

    new_apps.sort(key=lambda a: a["releaseDate"], reverse=True)

    return {
        "keywords": kw_list,
        "days": days,
        "total": len(new_apps),
        "apps": new_apps,
    }
