"""Module 2: Gemini-powered public discovery with Google Search grounding."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import httpx

PLATFORM_DOMAINS = {
    "linkedin": "LinkedIn", "x.com": "X", "twitter.com": "X", "youtube.com": "YouTube",
    "instagram.com": "Instagram", "facebook.com": "Facebook", "threads.net": "Threads",
}


def _citation_key(url: str) -> tuple[str, str] | None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    host = parsed.netloc.lower().removeprefix("www.")
    return host, parsed.path.rstrip("/").lower()


def _platform(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    host = parsed.netloc.lower().removeprefix("www.")
    platform = next((name for domain, name in PLATFORM_DOMAINS.items() if host == domain or host.endswith("." + domain)), None)
    if not platform:
        return None
    path = parsed.path.lower()
    if path in ("", "/") or any(x in path for x in ("/search", "/hashtag/", "/explore", "/login", "/about", "/help")):
        return None
    if platform == "LinkedIn" and not ("/in/" in path or "/company/" in path):
        return None
    return platform


async def discover_prospects(query: str, intent: dict, api_key: str, model: str) -> tuple[list[dict], list[str]]:
    """Ask Gemini to discover profiles; only return URLs present in Google's grounding citations."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = f"""Find relevant, publicly indexed people or businesses for this prospect search.
Search query: {query}
Parsed intent: {json.dumps(intent, ensure_ascii=False)}

Use Google Search grounding. Return JSON only, shaped as {{"prospects":[{{"name":"...","location":null,"social_link":[{{"platform":"...","link":"https://..."}}]}}]}}.
Use only actual profiles/pages directly supported by search results. Each name and profile URL must be supported by public evidence. Include only profile URLs on LinkedIn, X, YouTube, Instagram, Facebook, or Threads. Never return a generic search URL, guessed link, guessed contact, or unsupported location. Keep the result list small (up to 10), and return an empty array if evidence is insufficient. Contacts may be omitted."""
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }
    async with httpx.AsyncClient(timeout=35) as client:
        response = await client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
        response.raise_for_status()
        data = response.json()

    candidates = data.get("candidates", [])
    if not candidates:
        return [], []
    candidate = candidates[0]
    raw_text = "".join(part.get("text", "") for part in candidate.get("content", {}).get("parts", []))
    try:
        cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text, flags=re.I)
        if not cleaned.lstrip().startswith("{"):
            start, end = cleaned.find("{"), cleaned.rfind("}")
            cleaned = cleaned[start:end + 1] if start >= 0 and end > start else cleaned
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return [], []

    grounded_urls = set()
    grounding = candidate.get("groundingMetadata", {})
    for chunk in grounding.get("groundingChunks", []):
        web = chunk.get("web", {})
        if web.get("uri"):
            key = _citation_key(web["uri"])
            if key:
                grounded_urls.add(key)

    merged: dict[str, dict] = {}
    for row in parsed.get("prospects", []):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        name = row["name"].strip()
        if not name or len(name) > 120:
            continue
        profile_links = []
        for item in row.get("social_link", []):
            if not isinstance(item, dict) or not isinstance(item.get("link"), str):
                continue
            link = item["link"].rstrip("/")
            platform = _platform(link)
            # Grounding metadata is the URL allowlist, so model-generated URLs are discarded.
            if not platform or _citation_key(link) not in grounded_urls:
                continue
            profile_links.append({"platform": platform, "link": link})
        if not profile_links:
            continue
        key = re.sub(r"[^a-z0-9]", "", name.casefold())
        if key not in merged:
            merged[key] = {"name": name, "location": row.get("location") if isinstance(row.get("location"), str) else None,
                           "social_link": []}
        existing = {item["link"] for item in merged[key]["social_link"]}
        merged[key]["social_link"].extend(item for item in profile_links if item["link"] not in existing)

    prospects = list(merged.values())
    platforms = sorted({link["platform"] for prospect in prospects for link in prospect["social_link"]})
    return prospects, platforms
