# Groq Prospect Discovery

A two-module FastAPI app with a small web interface. A single Groq API key powers query interpretation and public web discovery using Groq's built-in browser search.

## Project modules

1. **Query & API** — `app/main.py` validates requests, interprets audience and location, exposes the endpoint, and serves the web UI.
2. **Web discovery** — `app/discovery.py` asks Groq browser search for multiple public source pages, fetches those pages, and extracts social profile URLs that are actual links on those pages. It associates names and locations from nearby page text, then consolidates repeated people conservatively. Founder searches exclude LinkedIn company pages. Model-invented profile links are never returned.

The response schemas live in `app/schemas.py`; the simple browser UI is `app/static/index.html`.

## Configure and run

The project uses one local environment file named `.env`. Put your Groq key in `GROQ_API_KEY` in that file. Keep the key private; `.env` is excluded from Git.

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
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

The built-in browser search tool requires a supported Groq model. This project defaults to `openai/gpt-oss-20b`; `openai/gpt-oss-120b` is another supported choice. Set `GROQ_MODEL` in `.env` if you want to change it. Groq account limits and browser-search availability apply.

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
    "location": {"city": "London", "state": null, "country": "United Kingdom"},
    "target_type": "individual"
  },
  "sources": [],
  "warnings": ["No publicly indexed profiles matched this search. Try adding a city or narrowing the audience."]
}
```

## Data handling and limitations

- Groq browser search is the discovery source. Search-result URLs are not returned as prospect profiles.
- Supported profile platforms: LinkedIn, X, YouTube, Instagram, Facebook, and Threads. A result must be an actual profile link found on a page returned by browser search.
- WhatsApp directories and platform-specific profile APIs are not implemented. Emails and phone numbers are omitted rather than inferred. This avoids fabricated or misattributed personal contact details.
- A source page supports public indexing, not identity verification or confirmed relevance. Review results before outreach.
- Each new search uses one Groq request for query interpretation and browser search. Repeated identical queries are cached in the running server for 15 minutes. Browser search may perform multiple search steps and is subject to model availability, account limits, billing, and quotas. Check [Groq's browser search docs](https://console.groq.com/docs/tool-use/built-in-tools/browser-search) and [rate limits](https://console.groq.com/docs/rate-limits) if the API returns HTTP 429.

## Model and cost recommendation

The default is `openai/gpt-oss-20b`, which Groq lists as supporting browser search. Check the [Groq models page](https://console.groq.com/docs/models) for current model support and account limits. API quotas and pricing can change.

## Security

Do not commit `.env`, screenshots containing keys, or API responses that expose secrets. If a key has been shared publicly, revoke it in the provider console and create a replacement.
