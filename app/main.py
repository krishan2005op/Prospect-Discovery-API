"""Module 1: request validation, Gemini query understanding, routes, and UI."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from app.discovery import discover_prospects
from app.schemas import DiscoveryRequest, DiscoveryResponse

load_dotenv()
app = FastAPI(title="Prospect Discovery", version="1.1.0", description="Public-profile discovery powered by Gemini and Google Search grounding.")
UI = Path(__file__).parent / "static" / "index.html"


def _fallback_intent(query: str) -> dict:
    text = query.strip()
    loc_match = re.search(r"\b(?:in|near)\s+(.+)$", text, re.I)
    location_text = loc_match.group(1).strip(" .,!? ") if loc_match else ""
    city = location_text or None
    country = state = None
    if location_text:
        pieces = re.split(r"\s+in\s+", location_text, maxsplit=1, flags=re.I)
        city = pieces[0].strip() or None
        country = pieces[1].strip() if len(pieces) > 1 else None
        aliases = {"usa": "United States", "us": "United States", "uk": "United Kingdom",
                   "uae": "United Arab Emirates", "india": "India", "united states": "United States",
                   "united kingdom": "United Kingdom", "united arab emirates": "United Arab Emirates"}
        if country:
            country = aliases.get(country.casefold(), country)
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


async def understand_query(query: str, api_key: str, model: str) -> dict:
    prompt = ("Parse this prospect search. Return JSON only with audience, interest, location "
              "(city/state/country, each string or null), and target_type (individual or business). "
              "Do not add facts not present in the query. Query: " + query)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=18) as client:
            response = await client.post(url, headers={"x-goog-api-key": api_key}, json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
            })
            response.raise_for_status()
            parts = response.json()["candidates"][0]["content"]["parts"]
            intent = json.loads("".join(part.get("text", "") for part in parts))
            return intent if isinstance(intent, dict) else _fallback_intent(query)
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
        return _fallback_intent(query)


def _quota_warning(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        error = {}
    details = error.get("details", []) if isinstance(error, dict) else []
    detail_text = " ".join(str(item) for item in details).casefold()
    message = str(error.get("message", "")).casefold() if isinstance(error, dict) else ""
    if "free tier" in message + detail_text and ("per day" in message + detail_text or "requests" in message + detail_text):
        return "Gemini's daily free-tier request limit has been reached. Try again after it resets, or check your project's rate limits: https://ai.google.dev/gemini-api/docs/rate-limits."
    return "Gemini Search grounding quota is exhausted or unavailable for this project. Check AI Studio rate limits and plan access: https://ai.google.dev/gemini-api/docs/pricing."


@app.get("/", include_in_schema=False)
async def home():
    return FileResponse(UI)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


@app.get("/health")
async def health():
    return {"status": "ok", "gemini_configured": bool(os.getenv("GEMINI_API_KEY"))}


@app.post("/prospect-discovery", response_model=DiscoveryResponse)
async def prospect_discovery(body: DiscoveryRequest):
    query = body.query.strip()
    if len(query) < 3:
        raise HTTPException(status_code=422, detail="Enter a search query of at least 3 characters.")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[],
            warnings=["Gemini is not configured. Add GEMINI_API_KEY to the local .env file."])
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")
    intent = await understand_query(query, api_key, model)
    try:
        prospects, sources = await discover_prospects(query, intent, api_key, model)
        return DiscoveryResponse(success=True, query=query, total_prospects=len(prospects), prospects=prospects,
            interpreted_query=intent, sources=sources,
            warnings=[] if prospects else ["No publicly indexed profiles matched this search. Try adding a city or narrowing the audience, for example: SaaS founders in Bengaluru, India."])
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            warning = "Gemini rejected the API key or the project lacks access to this model. Check GEMINI_API_KEY and GEMINI_MODEL."
        elif exc.response.status_code == 429:
            warning = _quota_warning(exc.response)
        else:
            warning = "Gemini Search grounding returned an error. Check the model's Google Search grounding availability."
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[], interpreted_query=intent, warnings=[warning])
    except (httpx.TimeoutException, httpx.RequestError):
        return DiscoveryResponse(success=False, query=query, total_prospects=0, prospects=[], interpreted_query=intent,
            warnings=["Gemini is temporarily unavailable; please try again."])
