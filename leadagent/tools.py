"""The agent's tools. All of them use public, key-free endpoints."""
import ipaddress
import json
import socket
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; lead-research-agent/0.1)"}
PAGE_CHARS = 12_000


class ToolError(Exception):
    """A failure the model should see and can react to."""


def _check_public(url: str) -> None:
    """The model picks these URLs, so refuse anything that is not a public web address."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError(f"Not a web URL: {url}")
    try:
        infos = socket.getaddrinfo(parts.hostname, None)
    except socket.gaierror:
        raise ToolError(f"Domain does not resolve: {parts.hostname}") from None
    if any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos):
        raise ToolError(f"Refusing non-public address: {parts.hostname}")


def _get(url: str, **params) -> httpx.Response:
    try:
        with httpx.Client(headers=HEADERS, timeout=20) as client:
            for _ in range(6):
                _check_public(url)
                response = client.get(url, params=params or None)
                if not response.is_redirect:
                    break
                url, params = urljoin(str(response.url), response.headers["location"]), {}
            else:
                raise ToolError("Too many redirects")
    except httpx.HTTPError as exc:
        raise ToolError(f"{type(exc).__name__} fetching {url}") from exc
    if response.status_code >= 400:
        raise ToolError(f"HTTP {response.status_code} from {response.url}")
    return response


def fetch_page(url: str) -> dict:
    response = _get(url)
    soup = BeautifulSoup(response.text, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ").split())
    return {
        "source_url": str(response.url),
        "title": title,
        "text": text[:PAGE_CHARS],
        "truncated": len(text) > PAGE_CHARS,
    }


def search_news(query: str) -> dict:
    data = _get("https://hn.algolia.com/api/v1/search", query=query, tags="story",
                hitsPerPage=10).json()
    return {"results": [
        {"title": h.get("title"), "date": (h.get("created_at") or "")[:10], "url": h.get("url"),
         "source_url": f"https://news.ycombinator.com/item?id={h['objectID']}"}
        for h in data["hits"]
    ]}


BOARDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
}


def list_open_jobs(provider: str, board: str) -> dict:
    url = BOARDS[provider].format(board)
    data = _get(url).json()
    jobs = data if isinstance(data, list) else data.get("jobs", [])
    return {
        "source_url": url,
        "total_open_jobs": len(jobs),
        "jobs": [
            {"title": j.get("title") or j.get("text"), "location": _location(j)} for j in jobs
        ],
    }


def _location(job: dict) -> str:
    location = job.get("location")
    if isinstance(location, dict):
        return location.get("name", "")
    return location or job.get("categories", {}).get("location", "")


def _tool(name, description, properties):
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False,
        },
    }


TEXT = {"type": "string"}
SCHEMAS = [
    _tool("search_news", "Search Hacker News stories. Returns titles, dates and links.",
          {"query": TEXT}),
    _tool("fetch_page", "Fetch a public web page and return its visible text. Pages that render "
          "with JavaScript may come back nearly empty.", {"url": TEXT}),
    _tool("list_open_jobs", "List the open jobs on a company's public job board. `board` is the "
          "company's slug on that provider, for example 'acme'.",
          {"provider": {"type": "string", "enum": list(BOARDS)}, "board": TEXT}),
    _tool("submit_brief", "Submit the finished brief. Call this exactly once, at the end.", {
        "domain": {"type": ["string", "null"], "description": "Company website domain"},
        "what_they_do": TEXT,
        "sells_to": {"type": "string", "enum": ["businesses", "consumers", "unknown"]},
        "status": {"type": "string",
                   "enum": ["operating", "acquired", "shut_down", "not_found"]},
        "open_sales_roles": {"type": ["integer", "null"]},
        "verdict": {"type": "string", "enum": ["qualified", "not_qualified", "unverifiable"]},
        "reasoning": TEXT,
        "claims": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "claim": TEXT,
                "source_url": {"type": "string", "description": "source_url of a tool result"},
                "quote": {"type": "string", "description": "Exact words copied from that source"},
            },
            "required": ["claim", "source_url", "quote"], "additionalProperties": False}},
    }),
]
FUNCTIONS = {f.__name__: f for f in (search_news, fetch_page, list_open_jobs)}


def validate(name: str, arguments: dict) -> None:
    """The API does not promise arguments that match the schema, so check before running."""
    schema = next((t["input_schema"] for t in SCHEMAS if t["name"] == name), None)
    if schema is None:
        raise ToolError(f"Unknown tool: {name}")
    _match(arguments or {}, schema, name)


TYPES = {"object": dict, "array": list, "string": str, "integer": int, "null": type(None)}


def _match(value, schema: dict, path: str) -> None:
    names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if not isinstance(value, tuple(TYPES[n] for n in names)) or isinstance(value, bool):
        raise ToolError(f"{path} must be {' or '.join(names)}")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolError(f"{path} must be one of {schema['enum']}")
    if isinstance(value, dict):
        wrong = set(schema["properties"]) ^ set(value)
        if wrong:
            raise ToolError(f"{path} has missing or unknown fields: {sorted(wrong)}")
        for key, item in value.items():
            _match(item, schema["properties"][key], f"{path}.{key}")
    if isinstance(value, list):
        for index, item in enumerate(value):
            _match(item, schema["items"], f"{path}[{index}]")


def run(name: str, arguments: dict) -> str:
    return json.dumps(FUNCTIONS[name](**arguments), ensure_ascii=False)
