"""Module 2: grounded web discovery and source-backed profile consolidation."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

PLATFORM_DOMAINS = {
    "linkedin.com": "LinkedIn", "x.com": "X", "twitter.com": "X",
    "youtube.com": "YouTube", "instagram.com": "Instagram",
    "facebook.com": "Facebook", "threads.net": "Threads",
}
MAX_SOURCE_PAGES = 6
MAX_PROFILE_EVIDENCE = 40
MAX_PAGE_BYTES = 1_500_000


def _platform(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    host = parsed.netloc.lower().removeprefix("www.")
    platform = next((name for domain, name in PLATFORM_DOMAINS.items()
                     if host == domain or host.endswith("." + domain)), None)
    if not platform:
        return None
    path = parsed.path.lower()
    if path in ("", "/") or any(x in path for x in ("/search", "/hashtag/", "/explore", "/login", "/about", "/help")):
        return None
    if platform == "LinkedIn" and not ("/in/" in path or "/company/" in path):
        return None
    if platform == "YouTube" and not any(x in path for x in ("/@", "/channel/", "/c/", "/user/")):
        return None
    if platform == "Threads" and not path.startswith("/@"):
        return None
    return platform


def _canonical_profile_url(url: str, base_url: str = "") -> tuple[str, str] | None:
    absolute = urljoin(base_url, url.strip())
    parsed = urlparse(absolute)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        return None
    host = parsed.netloc.lower().removeprefix("www.")
    platform = _platform(urlunparse(("https", host, parsed.path, "", "", "")))
    if not platform:
        return None
    # Drop tracking parameters and fragments; profile identity is in the path.
    clean = urlunparse(("https", host, parsed.path.rstrip("/"), "", "", ""))
    return clean, platform


def _public_https_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        return False
    try:
        address = ipaddress.ip_address(host)
        if not address.is_global:
            return False
    except ValueError:
        pass
    return True


class _PageLinks(HTMLParser):
    """Extract public profile anchors with their nearby visible source text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.open_anchor: dict | None = None
        self.anchors: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.open_anchor = {"href": href, "start": len(self.text), "end": None, "label": ""}

    def handle_data(self, data: str) -> None:
        self.text += data
        if self.open_anchor is not None:
            self.open_anchor["label"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.open_anchor is not None:
            self.open_anchor["end"] = len(self.text)
            self.anchors.append(self.open_anchor)
            self.open_anchor = None

    def profile_evidence(self, base_url: str, title: str) -> list[dict]:
        evidence = []
        for anchor in self.anchors:
            parsed = _canonical_profile_url(anchor["href"], base_url)
            if not parsed:
                continue
            profile_url, platform = parsed
            before = list(re.finditer(r"#\s*\d+", self.text[:anchor["start"]]))
            if before:
                row_start = before[-1].start()
                next_rank = re.search(r"#\s*\d+", self.text[anchor["end"] or anchor["start"]:])
                row_end = (anchor["end"] or anchor["start"]) + next_rank.start() if next_rank else min(len(self.text), row_start + 900)
                row = re.sub(r"\s+", " ", self.text[row_start:row_end]).strip()
            else:
                start = max(0, anchor["start"] - 240)
                end = min(len(self.text), (anchor["end"] or anchor["start"]) + 240)
                row = re.sub(r"\s+", " ", self.text[start:end]).strip()
            context = f"{title[:160]} | {row[:700]}"
            evidence.append({"name_hint": anchor["label"].strip()[:100], "platform": platform,
                             "profile_url": profile_url, "source_title": title[:160],
                             "row": row[:700], "context": context[:900]})
        return evidence


def _name_from_evidence(item: dict) -> str | None:
    """Recover a displayed name from the cited source row or profile slug."""
    hint = item.get("name_hint", "").strip()
    if hint and len(hint.split()) >= 2 and len(hint) <= 100:
        return hint
    parsed = urlparse(item["profile_url"])
    slug = parsed.path.rstrip("/").split("/")[-1]
    slug_parts = re.split(r"[-_.]+", slug)
    if slug_parts and re.fullmatch(r"(?=.*\d)[a-z0-9]+", slug_parts[-1], re.I):
        slug_parts.pop()
    slug_key = "".join(re.sub(r"[^a-z0-9]", "", part.casefold()) for part in slug_parts)
    row = item.get("row", "")
    normalized = []
    offsets = []
    for index, character in enumerate(row):
        if character.isalnum():
            normalized.append(character.casefold())
            offsets.append(index)
    row_key = "".join(normalized)
    found = row_key.find(slug_key) if slug_key else -1
    if found >= 0:
        start = offsets[found]
        end = offsets[found + len(slug_key) - 1] + 1
        name = re.sub(r"\s+", " ", row[start:end]).strip(" #|,-")
        if len(name.split()) >= 2 and len(name) <= 100:
            return name
    # Remove common numeric suffixes used in usernames (e.g. amitgiri20).
    simple_slug = re.sub(r"\d+$", "", slug_key)
    found = row_key.find(simple_slug) if simple_slug and simple_slug != slug_key else -1
    if found >= 0:
        start = offsets[found]
        end = offsets[found + len(simple_slug) - 1] + 1
        name = re.sub(r"\s+", " ", row[start:end]).strip(" #|,-")
        if len(name.split()) >= 2 and len(name) <= 100:
            return name

    # Many founder directories render a ranked card as "#3Full NameState, City...".
    city = item.get("_requested_city", "")
    if city:
        city_at = row.casefold().find(city.casefold())
        if city_at >= 0:
            prefix = row[:city_at]
            state_names = ("Karnataka", "Maharashtra", "Delhi", "Tamil Nadu", "Telangana", "Gujarat",
                           "Uttar Pradesh", "West Bengal", "Rajasthan", "Kerala", "Punjab", "Haryana",
                           "Andhra Pradesh", "Madhya Pradesh", "New York", "California", "Texas",
                           "District of Columbia", "England", "Scotland")
            state_matches = [m for state in state_names for m in re.finditer(re.escape(state), prefix, re.I)]
            if state_matches:
                prefix = prefix[:max(state_matches, key=lambda match: match.start()).start()]
            name = re.sub(r"^#\s*\d+", "", prefix).strip(" #|,-")
            name = re.sub(r"\s+", " ", name)
            if len(name.split()) >= 2 and len(name) <= 100:
                return name
    return None


def _location_from_evidence(item: dict) -> str | None:
    city = item.get("_requested_city", "").strip()
    row = item.get("row", "")
    if not city or city.casefold() not in row.casefold():
        return None
    city_match = re.search(re.escape(city), row, re.I)
    prefix = row[:city_match.start()] if city_match else ""
    state_names = ("Karnataka", "Maharashtra", "Delhi", "Tamil Nadu", "Telangana", "Gujarat",
                   "Uttar Pradesh", "West Bengal", "Rajasthan", "Kerala", "Punjab", "Haryana",
                   "Andhra Pradesh", "Madhya Pradesh", "New York", "California", "Texas",
                   "District of Columbia", "England", "Scotland")
    state_matches = [m for state in state_names for m in re.finditer(re.escape(state), prefix, re.I)]
    state = max(state_matches, key=lambda match: match.start()).group(0) if state_matches else ""
    location_parts = [part.strip(" ,") for part in (state, city) if part.strip(" ,")]
    country = item.get("_requested_country", "").strip()
    aliases = {"usa": ("usa", "united states"), "uk": ("uk", "united kingdom"),
               "uae": ("uae", "united arab emirates"), "india": ("india",)}
    country_tokens = aliases.get(country.casefold(), (country.casefold(),))
    title = item.get("source_title", "").casefold()
    if country and any(token and token in title for token in country_tokens):
        location_parts.append(country)
    return ", ".join(location_parts) or None


async def _read_grounded_page(client: httpx.AsyncClient, source_url: str) -> tuple[str, str, str] | None:
    """Resolve a Google grounding link, then read a small public HTML page without logging in."""
    if not _public_https_url(source_url):
        return None
    try:
        async with client.stream("GET", source_url) as response:
            if not response.is_success:
                return None
            final_url = str(response.url)
            if not _public_https_url(final_url):
                return None
            content_type = response.headers.get("content-type", "").lower()
            if "html" not in content_type and "text/" not in content_type:
                # A direct profile citation is useful even when the platform hides its page body.
                direct = _canonical_profile_url(final_url)
                if direct:
                    return final_url, "", ""
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                remaining = MAX_PAGE_BYTES - len(body)
                if remaining <= 0:
                    break
                body.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    break
            title_match = re.search(rb"<title[^>]*>(.*?)</title>", body, re.I | re.S)
            title = re.sub(r"\s+", " ", title_match.group(1).decode("utf-8", "ignore"))[:160] if title_match else ""
            return final_url, bytes(body).decode("utf-8", "ignore"), title
    except (httpx.HTTPError, ValueError):
        return None


async def _grounded_evidence(query: str, intent: dict, api_key: str, model: str) -> tuple[list[dict], dict | None]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = f"""First understand the search query and then use Google Search to find up to 5 publicly indexed social or professional profile pages for it.
Request: {query}

Start your answer with exactly one line in this format:
QUERY_INTENT: {{"audience":"...","interest":"...","location":{{"city":null,"state":null,"country":null}},"target_type":"individual"}}
Use null for unknown location fields and choose target_type as individual or business. Then briefly describe the search sources you found. Do not invent names or URLs. Prefer pages that explicitly identify the person/business and link to a public LinkedIn, X, YouTube, Instagram, Facebook, or Threads profile. Do not include contact information. If no source-backed profiles are found, say so."""
    async with httpx.AsyncClient(timeout=40) as client:
        response = await client.post(url, headers={"x-goog-api-key": api_key}, json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0},
        })
        response.raise_for_status()
        data = response.json()
        candidates = data.get("candidates", [])
        if not candidates:
            return [], None
        answer = "".join(part.get("text", "") for part in candidates[0].get("content", {}).get("parts", []))
        intent = None
        match = re.search(r"QUERY_INTENT:\s*(\{[^\r\n]+\})", answer, re.I)
        if match:
            try:
                parsed_intent = json.loads(match.group(1))
                if isinstance(parsed_intent, dict) and isinstance(parsed_intent.get("location"), dict):
                    intent = parsed_intent
            except (json.JSONDecodeError, TypeError):
                pass
        chunks = candidates[0].get("groundingMetadata", {}).get("groundingChunks", [])
        cited_sources = []
        seen = set()
        for chunk in chunks:
            source = chunk.get("web", {})
            source_url = source.get("uri", "")
            if source_url and source_url not in seen and _public_https_url(source_url):
                seen.add(source_url)
                cited_sources.append((source_url, source.get("title", "")))
            if len(cited_sources) >= MAX_SOURCE_PAGES:
                break
        if not cited_sources:
            return [], intent

        async with httpx.AsyncClient(timeout=12, follow_redirects=True, max_redirects=5,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; ProspectDiscovery/1.0)"}) as client:
            pages = await asyncio.gather(*(_read_grounded_page(client, source,)
                                           for source, _ in cited_sources))
        evidence: list[dict] = []
        effective_intent = parsed_intent or intent
        location_intent = effective_intent.get("location") if isinstance(effective_intent.get("location"), dict) else {}
        requested_city = str(location_intent.get("city") or "").strip()
        requested_country = str(location_intent.get("country") or "").strip()
        for (source_url, source_title), page in zip(cited_sources, pages):
            if not page:
                continue
            final_url, html, page_title = page
            direct = _canonical_profile_url(final_url)
            title = page_title or source_title
            if direct:
                item = {"name_hint": title, "platform": direct[1], "profile_url": direct[0],
                        "source_title": title[:160], "row": title[:700], "context": title[:900],
                        "_requested_city": requested_city, "_requested_country": requested_country}
                name = _name_from_evidence(item)
                if name:
                    item["name"] = name
                    item["location"] = _location_from_evidence(item)
                    evidence.append(item)
                continue
            parser = _PageLinks()
            try:
                parser.feed(html)
            except Exception:
                continue
            for item in parser.profile_evidence(final_url, title):
                item["_requested_city"] = requested_city
                item["_requested_country"] = requested_country
                row_text = item["row"].casefold()
                title_text = item["source_title"].casefold()
                if requested_city:
                    city_aliases = {"bengaluru": ("bengaluru", "bangalore"),
                                    "bangalore": ("bengaluru", "bangalore"),
                                    "washington dc": ("washington dc", "washington, d.c.", "washington d.c.")}
                    aliases = city_aliases.get(requested_city.casefold(), (requested_city.casefold(),))
                    if not any(alias in row_text for alias in aliases):
                        continue
                if requested_country:
                    country_aliases = {"usa": ("usa", "united states"), "united states": ("usa", "united states"),
                                       "uk": ("uk", "united kingdom"), "united kingdom": ("uk", "united kingdom"),
                                       "uae": ("uae", "united arab emirates"),
                                       "united arab emirates": ("uae", "united arab emirates"),
                                       "india": ("india",)}
                    aliases = country_aliases.get(requested_country.casefold(), (requested_country.casefold(),))
                    if not any(alias in title_text or alias in row_text for alias in aliases):
                        continue
                name = _name_from_evidence(item)
                if not name:
                    continue
                item["name"] = name
                item["location"] = _location_from_evidence(item)
                evidence.append(item)
                if len(evidence) >= MAX_PROFILE_EVIDENCE:
                    break
            if len(evidence) >= MAX_PROFILE_EVIDENCE:
                break

    # The profile URL and nearby identity text come directly from the cited page's HTML.
    unique = {}
    for item in evidence:
        unique.setdefault(item["profile_url"], item)
    return list(unique.values())[:MAX_PROFILE_EVIDENCE], intent


async def discover_prospects(query: str, intent: dict, api_key: str, model: str) -> tuple[list[dict], list[str], dict | None]:
    """Discover and consolidate profile anchors that appear on Gemini-grounded public pages."""
    evidence, parsed_intent = await _grounded_evidence(query, intent, api_key, model)
    if not evidence:
        return [], [], parsed_intent
    merged: dict[str, dict] = {}
    for source in evidence:
        name = source.get("name")
        link = source.get("profile_url")
        if not name or not link:
            continue
        profile = {"platform": source["platform"], "link": link}
        key = re.sub(r"[^a-z0-9]", "", name.casefold())
        if key not in merged:
            merged[key] = {"name": name.strip(), "location": source.get("location"), "social_link": []}
        if profile not in merged[key]["social_link"]:
            merged[key]["social_link"].append(profile)

    prospects = list(merged.values())
    platforms = sorted({link["platform"] for prospect in prospects for link in prospect["social_link"]})
    return prospects, platforms, parsed_intent
