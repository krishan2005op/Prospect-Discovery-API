"""Module 2: Groq browser-search discovery and source-backed profile consolidation."""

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
MAX_SOURCE_PAGES = 12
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
    hint = re.sub(r"\s*(?:\||[-–—])\s*(?:LinkedIn|X|YouTube|Instagram|Facebook|Threads)\s*$", "", hint, flags=re.I)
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


def _citation_sources(message: dict) -> list[tuple[str, str]]:
    """Extract source URLs from Groq browser-search results and citation metadata."""
    sources: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(source: object) -> None:
        if not isinstance(source, dict):
            return
        source_url = source.get("url") or source.get("uri") or source.get("source_url")
        title = source.get("title") or source.get("name") or ""
        if isinstance(source_url, str) and source_url not in seen and _public_https_url(source_url):
            seen.add(source_url)
            sources.append((source_url, str(title)))

    # Groq exposes built-in search output as executed_tools[].search_results.results.
    # Browser search can also return browser_results; preserve both response forms.
    executed_tools = message.get("executed_tools", [])
    if isinstance(executed_tools, list):
        for tool in executed_tools:
            if not isinstance(tool, dict):
                continue
            search_results = tool.get("search_results", {})
            if isinstance(search_results, dict):
                results = search_results.get("results", [])
                if isinstance(results, list):
                    for result in results:
                        add(result)
            browser_results = tool.get("browser_results", [])
            if isinstance(browser_results, list):
                for result in browser_results:
                    add(result)

    for field in ("annotations", "citations", "sources"):
        annotations = message.get(field, [])
        if not isinstance(annotations, list):
            continue
        for annotation in annotations:
            if not isinstance(annotation, dict):
                continue
            add(annotation.get("url_citation") or annotation.get("citation") or annotation)
    return sources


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
    url = "https://api.groq.com/openai/v1/chat/completions"
    prompt = f"""Use browser search to find multiple publicly indexed people matching this query and their public social or professional profiles. Return up to 15 distinct people, searching across multiple relevant pages and directories. Prefer individual founder profiles, not company pages. Search several query variations if needed (for example, founder directories, startup portfolios, and LinkedIn people profiles).
Request: {query}

Return exactly this plain-text structure (no markdown fences):
QUERY_INTENT: {{"audience":"...","interest":"...","location":{{"city":null,"state":null,"country":null}},"target_type":"individual"}}
SOURCE_URLS:
https://... (one exact URL from your browser search per line; up to 12 distinct relevant pages)

Use null for unknown location fields and choose target_type as individual or business. Do not invent names or URLs. Prefer pages that explicitly identify people/businesses and link to public LinkedIn, X, YouTube, Instagram, Facebook, or Threads profiles. Do not include contact information. If no qualifying search results exist, leave SOURCE_URLS empty."""
    async with httpx.AsyncClient(timeout=40) as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [{"type": "browser_search"}],
            "tool_choice": "required",
            "temperature": 1,
            "max_completion_tokens": 2048,
            "reasoning_effort": "low",
        })
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices", [])
        if not choices:
            return [], None
        message = choices[0].get("message", {})
        answer = message.get("content", "") or ""
        model_intent = None
        parsed_intent = None
        match = re.search(r"QUERY_INTENT:\s*(\{[^\r\n]+\})", answer, re.I)
        if match:
            try:
                parsed_intent = json.loads(match.group(1))
                if isinstance(parsed_intent, dict) and isinstance(parsed_intent.get("location"), dict):
                    model_intent = parsed_intent
            except (json.JSONDecodeError, TypeError):
                pass
        # Groq returns structured URL annotations for web citations. The prompt's
        # explicit URLs remain a fallback for compatible response variants.
        cited_sources = _citation_sources(message)
        seen = {source_url for source_url, _ in cited_sources}
        for source_url in re.findall(r"https?://[^\s<>\"\])}]+", answer):
            source_url = source_url.rstrip(".,;:!?'")
            if source_url and source_url not in seen and _public_https_url(source_url):
                seen.add(source_url)
                cited_sources.append((source_url, ""))
            if len(cited_sources) >= MAX_SOURCE_PAGES:
                break
        if not cited_sources:
            return [], model_intent or intent

        async with httpx.AsyncClient(timeout=12, follow_redirects=True, max_redirects=5,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; ProspectDiscovery/1.0)"}) as client:
            pages = await asyncio.gather(*(_read_grounded_page(client, source,)
                                           for source, _ in cited_sources))
        evidence: list[dict] = []
        # Query parsing from the user's own wording is more reliable for strict
        # location filtering than a generated summary line.
        effective_intent = intent
        location_intent = effective_intent.get("location") if isinstance(effective_intent.get("location"), dict) else {}
        requested_city = str(location_intent.get("city") or "").strip()
        requested_country = str(location_intent.get("country") or "").strip()
        target_type = str(effective_intent.get("target_type") or "individual").casefold()
        for (source_url, source_title), page in zip(cited_sources, pages):
            # Social profile pages often redirect automated requests to login pages.
            # A structured Groq citation plus its result title still gives us a
            # source-backed public profile URL and displayed name.
            direct_source = _canonical_profile_url(source_url)
            if not page:
                if direct_source and source_title and not (
                    target_type == "individual" and direct_source[1] == "LinkedIn"
                    and "/company/" in urlparse(direct_source[0]).path.casefold()
                ):
                    item = {"name_hint": source_title, "platform": direct_source[1],
                            "profile_url": direct_source[0], "source_title": source_title[:160],
                            "row": source_title[:700], "context": source_title[:900],
                            "_requested_city": requested_city, "_requested_country": requested_country}
                    name = _name_from_evidence(item)
                    if name:
                        item["name"] = name
                        item["location"] = None
                        evidence.append(item)
                continue
            final_url, html, page_title = page
            direct = direct_source or _canonical_profile_url(final_url)
            title = (source_title or page_title) if direct_source else (page_title or source_title)
            if direct:
                if target_type == "individual" and direct[1] == "LinkedIn" and "/company/" in urlparse(direct[0]).path.casefold():
                    continue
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
                if target_type == "individual" and item["platform"] == "LinkedIn" and "/company/" in urlparse(item["profile_url"]).path.casefold():
                    continue
                item["_requested_city"] = requested_city
                item["_requested_country"] = requested_country
                row_text = item["row"].casefold()
                title_text = item["source_title"].casefold()
                if requested_city:
                    city_aliases = {"bengaluru": ("bengaluru", "bangalore"),
                                    "bangalore": ("bengaluru", "bangalore"),
                                    "washington dc": ("washington dc", "washington, d.c.", "washington d.c.")}
                    aliases = city_aliases.get(requested_city.casefold(), (requested_city.casefold(),))
                    if not any(alias in row_text or alias in title_text for alias in aliases):
                        continue
                if requested_country and not requested_city:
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
    return list(unique.values())[:MAX_PROFILE_EVIDENCE], model_intent or intent


async def discover_prospects(query: str, intent: dict, api_key: str, model: str) -> tuple[list[dict], list[str], dict | None]:
    """Discover and consolidate profile anchors found on Groq browser-search pages."""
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
