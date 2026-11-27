"""Module 1: request validation, API routes, and UI."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from app.discovery import discover_prospects
from app.schemas import DiscoveryRequest, DiscoveryResponse

load_dotenv()
app = FastAPI(title="Prospect Discovery", version="1.2.0", description="Public-profile discovery powered by Groq browser search.")
UI = Path(__file__).parent / "static" / "index.html"
DISCOVERY_CACHE_TTL = 15 * 60
_discovery_cache: dict[str, tuple[float, dict]] = {}


def _fallback_intent(query: str) -> dict:
    text = query.strip()
    loc_match = re.search(r"\b(?:in|near)\s+(.+)$", text, re.I)
    location_text = loc_match.group(1).strip(" .,!? ") if loc_match else ""
    city = location_text or None
    country = state = None
    if location_text:
        aliases = {"usa": "United States", "us": "United States", "uk": "United Kingdom",
                   "uae": "United Arab Emirates", "india": "India", "united states": "United States",
                   "united kingdom": "United Kingdom", "united arab emirates": "United Arab Emirates"}
        pieces = [piece.strip() for piece in location_text.split(",") if piece.strip()]
        if len(pieces) > 1:
            country = aliases.get(pieces[-1].casefold())
            if country:
                city = pieces[0]
                state = ", ".join(pieces[1:-1]) or None
            else:
                city = pieces[0]
                state = ", ".join(pieces[1:]) or None
        else:
            pieces = re.split(r"\s+in\s+", location_text, maxsplit=1, flags=re.I)
            city = pieces[0].strip() or None
            country = pieces[1].strip() if len(pieces) > 1 else None
            if country:
                country = aliases.get(country.casefold(), country)
            elif city and city.casefold() in aliases:
                country, city = aliases[city.casefold()], None
        if city and not country:
            for suffix in sorted(aliases, key=len, reverse=True):
                if city.casefold().endswith(" " + suffix):
                    city = city[:-(len(suffix) + 1)].strip()
                    country = aliases[suffix]
                    break
        if city and city.casefold() in {"washington dc", "washington, d.c.", "washington d.c."}:
            city, state, country = "Washington DC", "District of Columbia", country or "United States"
        elif city and city.casefold() == "new york" and country:
            state = "New York"
    audience = re.sub(r"\b(?:in|near)\s+.+$", "", text, flags=re.I).strip()
    interest = re.sub(r"\b(lovers?|fans?|enthusiasts?|owners?|founders?|professionals?|agencies|agency)\b", "", audience, flags=re.I).strip()
    return {"audience": audience or text, "interest": interest or audience or text,
            "location": {"city": city, "state": state, "country": country},
            "target_type": "business" if re.search(r"owner|agency|company|business", audience, re.I) else "individual"}


def _merge_intent(fallback: dict, model_intent: dict | None) -> dict:
    """Keep query wording and parsed locations authoritative; use model only to fill gaps."""
    if not isinstance(model_intent, dict):
        return fallback
    result = dict(model_intent)
    for field in ("audience", "interest", "target_type"):
        result[field] = fallback.get(field) or model_intent.get(field)
    fallback_location = fallback.get("location", {})
    model_location = model_intent.get("location", {})
    if not isinstance(model_location, dict):
        model_location = {}
    result["location"] = {
        field: fallback_location.get(field) or model_location.get(field)
        for field in ("city", "state", "country")
    }
    return result


def _quota_warning(response: httpx.Response) -> str:
    if response.status_code == 429:
        return "Groq's request or token limit has been reached. Check your Groq account limits and billing, then try again later."
    return "Groq browser search is currently unavailable. Check your Groq account limits and service status."


def _provider_error_detail(response: httpx.Response) -> str:
    """Return a short provider message, removing the configured key if echoed."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    if isinstance(error, dict):
        message = error.get("message", "")
    elif isinstance(error, str):
        message = error
    else:
        message = ""
    message = re.sub(r"\s+", " ", str(message)).strip()
    api_key = os.getenv("GROQ_API_KEY", "")
    if api_key:
        message = message.replace(api_key, "[redacted]")
    return message[:240]


@app.get("/", include_in_schema=False)
async def home():
    return FileResponse(UI)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/health")
async def health():
    return {"status": "ok", "groq_configured": bool(os.getenv("GROQ_API_KEY"))}


@app.post("/prospect-discovery", response_model=DiscoveryResponse)
async def prospect_discovery(body: DiscoveryRequest):
    query = body.query.strip()
    if len(query) < 3:
        raise HTTPException(status_code=422, detail="Enter a search query of at least 3 characters.")
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[],
            warnings=["Groq is not configured. Add GROQ_API_KEY to the local .env file."])
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    cache_key = query.casefold()
    now = time.monotonic()
    cached = _discovery_cache.get(cache_key)
    if cached and now - cached[0] < DISCOVERY_CACHE_TTL:
        return DiscoveryResponse(**cached[1])
    intent = _fallback_intent(query)
    try:
        prospects, sources, model_intent = await discover_prospects(query, intent, api_key, model)
        intent = _merge_intent(intent, model_intent)
        result = DiscoveryResponse(success=True, query=query, total_prospects=len(prospects), prospects=prospects,
            interpreted_query=intent, sources=sources,
            warnings=[] if prospects else ["Search completed, but no usable public profile citations were found. Try a broader audience or remove the city to widen the search."])
        # Cache successful discoveries, but let empty searches retry on the next submit.
        if prospects:
            _discovery_cache[cache_key] = (time.monotonic(), result.model_dump())
        if len(_discovery_cache) > 128:
            oldest = min(_discovery_cache, key=lambda key: _discovery_cache[key][0])
            _discovery_cache.pop(oldest, None)
        return result
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            warning = "Groq rejected the API key or model. Check GROQ_API_KEY and GROQ_MODEL in .env."
        elif exc.response.status_code == 429:
            warning = _quota_warning(exc.response)
        else:
            detail = _provider_error_detail(exc.response)
            warning = f"Groq rejected the search request (HTTP {exc.response.status_code}): {detail}" if detail else \
                f"Groq rejected the search request (HTTP {exc.response.status_code}). Check GROQ_MODEL and browser-search access."
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[], interpreted_query=intent, warnings=[warning])
    except (httpx.TimeoutException, httpx.RequestError):
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[], interpreted_query=intent,
            warnings=["Groq is temporarily unavailable; please try again."])
