# Groq Prospect Discovery

I built this as a small FastAPI app with a simple web page. I use Groq for query interpretation and web search.

## Project modules

1. **API and UI** — I validate search requests and serve the page from `app/main.py`.
2. **Discovery** — In `app/discovery.py`, I search public web pages and collect profile links that appear on those pages. I skip LinkedIn company pages when I search for founders.

I keep the response schemas in `app/schemas.py` and the web page in `app/static/index.html`.

## Setup

I use a local `.env` file for my Groq settings:

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
```

I create a virtual environment and install the packages:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

I start the app with:

```powershell
uvicorn app.main:app --reload --port 4000
```

I open `http://localhost:4000` to use the app. I can open `http://localhost:4000/docs` for the API docs and `http://localhost:4000/health` to check the app status. I keep the server terminal open while I use the app.

The default model is `openai/gpt-oss-20b`. I can also set `GROQ_MODEL=openai/gpt-oss-120b` in `.env`. Search availability and limits depend on my Groq account.

## API

I send a `POST` request to `/prospect-discovery` with a query like:

```json
{"query":"Startup founders in London UK"}
```

The API returns prospect profiles found on public source pages. A response can look like this when no profiles match:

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
  "warnings": ["Search completed, but no usable public profile citations were found."]
}
```

## Data and limits

- I return profile links only when they are found on pages returned by web search.
- I support LinkedIn, X, YouTube, Instagram, Facebook, and Threads.
- I do not collect emails or phone numbers, and I do not use WhatsApp directories or platform-specific profile APIs.
- I cannot confirm a person’s identity or relevance from a public source alone.
- I cache successful searches in memory for 15 minutes. Search results and request limits depend on Groq. I check [Groq browser search](https://console.groq.com/docs/tool-use/built-in-tools/browser-search) and [Groq rate limits](https://console.groq.com/docs/rate-limits) when a request hits a limit.

## Security

I keep `.env` out of Git and do not publish API keys in screenshots or logs. If I expose a key, I revoke it and create a new one.
