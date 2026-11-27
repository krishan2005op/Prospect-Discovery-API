# Gemini Prospect Discovery

A two-module FastAPI app with a small web interface. A single Gemini API key powers both natural-language query understanding and public web discovery using Google Search grounding.

## Project modules

1. **Query & API** — `app/main.py` validates requests, understands audience and location with Gemini, exposes the endpoint, and serves the web UI.
2. **Grounded discovery** — `app/discovery.py` asks Gemini to search public web results, follows only the cited public source pages, and extracts social profile URLs that are actual links on those pages. It associates names and locations from nearby page text, then consolidates repeated people conservatively. Model-invented links are never returned.

The response schemas live in `app/schemas.py`; the simple browser UI is `app/static/index.html`.

## Configure and run

The project uses one local environment file named `.env`. Put your Google AI Studio key in `GEMINI_API_KEY` in that file. Keep the key private; `.env` is excluded from Git.

```dotenv
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash-lite
```

Create the environment and install packages:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Run the server:

```powershell
uvicorn app.main:app --reload --port 4000
```

Keep that terminal open while using the app. Pressing `Ctrl+C` or closing the terminal stops Uvicorn; the browser will then show `Failed to fetch` / `ERR_CONNECTION_REFUSED` until the server is started again. Do not add a trailing `\` to the command in PowerShell.

Open `http://localhost:4000`. Interactive API documentation is at `http://localhost:4000/docs`; health status is at `/health`.

Google Search grounding and model availability depend on the Gemini API project and its current plan/region. Use an available Gemini model that supports Search grounding by setting `GEMINI_MODEL` in `.env`.

## API

`POST /prospect-discovery`

```json
{"query":"Startup founders in London UK"}
```

The response follows this shape (the people and links below are intentionally empty; the application does not include mock prospects):

```json
{
  "success": true,
  "query": "Startup founders in London UK",
  "total_prospects": 0,
  "prospects": [],
  "interpreted_query": {
    "audience": "Startup founders",
    "interest": "Startup",
    "location": {"city": "London", "state": null, "country": "United Kingdom"},
    "target_type": "individual"
  },
  "sources": [],
  "warnings": ["No publicly indexed profiles matched this search. Try adding a city or narrowing the audience."]
}
```

## Data handling and limitations

- Google Search grounding is the discovery source. Google search-result URLs are not returned as prospect profiles.
- Supported profile platforms: LinkedIn, X, YouTube, Instagram, Facebook, and Threads. A result must be an actual profile link found on a page cited by Gemini's Google Search grounding response.
- WhatsApp directories and platform-specific profile APIs are not implemented. Emails and phone numbers are omitted rather than inferred. This avoids fabricated or misattributed personal contact details.
- A cited URL supports public indexing, not identity verification or confirmed relevance. The location field is only included when Gemini returns it from source evidence. Review results before outreach.
- Each new search uses one Gemini request for both intent understanding and Google Search grounding. Repeated identical queries are cached in the running server for 15 minutes. Grounding may still trigger multiple searches and is subject to model availability, account limits, billing, and quotas. Check [Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) if the API returns HTTP 429.

## Model and cost recommendation

The default is `gemini-2.5-flash-lite`. It successfully called Google Search grounding with the configured key during live validation. Google lists free Search-grounding quota for Gemini 2.5 Flash and Flash-Lite; quotas and model availability can change. Measure response time and relevance quality using the five required sample queries in your own API project; this project's live run records only the results shown in the conversation. See [Google's current API pricing and grounding quotas](https://ai.google.dev/gemini-api/docs/pricing).

## Security

Do not commit `.env`, screenshots containing keys, or API responses that expose secrets. If a key has been shared publicly, revoke it in Google AI Studio and create a replacement.
