"""The agent's tools. All of them use public, key-free endpoints."""
import ipaddress
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor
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
    # Some sites redirect in the HTML instead of with a 3xx. Follow it once.
    refresh = soup.find("meta", attrs={"http-equiv": re.compile("^refresh$", re.I)})
    target = re.search(r"url\s*=\s*['\"]?([^'\"]+)", refresh.get("content", ""), re.I) if refresh else None
    if target:
        response = _get(urljoin(str(response.url), target[1].strip()))
        soup = BeautifulSoup(response.text, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ").split())
    return {
        "requested_url": url,
        "source_url": str(response.url),
        "title": title,
        "text": text[:PAGE_CHARS],
        "truncated": len(text) > PAGE_CHARS,
    }


def search_news(query: str) -> dict:
    data = _get("https://hn.algolia.com/api/v1/search", query=query, tags="story",
                hitsPerPage=10).json()
    found = {"results": [
        {"title": h.get("title"), "date": (h.get("created_at") or "")[:10], "url": h.get("url"),
         "source_url": f"https://news.ycombinator.com/item?id={h['objectID']}"}
        for h in data["hits"]
    ]}
    if not found["results"]:
        found["note"] = ("No headline contains all of these words. That says nothing about the company. "
                         "Try once more with one or two words, or use fetch_page.")
    return found


BOARDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
}


# The sales role definition from the brief. Counting is code's job: in v1 the model counted long
# lists by eye and got three of twelve companies wrong.
SALES_ROLE = re.compile(
    r"account executive|account manager|sales development|business development representative"
    r"|sales manager|head of sales|\b[bs]dr\b", re.I)


def find_open_roles(board: str) -> dict:
    """Look on every provider at once. Companies leave old boards online when they move."""
    def look(provider):
        url = BOARDS[provider].format(board)
        try:
            data = _get(url).json()
        except ToolError as exc:
            return provider, url, None, str(exc)
        return provider, url, data if isinstance(data, list) else data.get("jobs", []), None

    with ThreadPoolExecutor(len(BOARDS)) as pool:
        looked = list(pool.map(look, BOARDS))
    boards = []
    for provider, url, jobs, _ in looked:
        if jobs is not None:
            titles = [job.get("title") or job.get("text") for job in jobs]
            sales = [title.strip() for title in titles if SALES_ROLE.search(title)]
            boards.append({"provider": provider, "source_url": url, "total_open_jobs": len(jobs),
                           "sales_role_count": len(sales), "sales_roles": sales,
                           "summary": f"{len(sales)} sales roles among {len(jobs)} open jobs"})
    if not boards:
        raise ToolError(f"No public job board called '{board}' on {', '.join(BOARDS)}")
    boards.sort(key=lambda b: -b["total_open_jobs"])
    failed = [f"{provider}: {error}" for provider, _, _, error in looked
              if error and "HTTP 404" not in error]
    return {"boards": boards, "could_not_check": failed}


def _bought(company: str) -> re.Pattern:
    """Matches a headline in which the company is the one being bought, not the buyer."""
    name = rf"\b{re.escape(company)}\b"
    return re.compile(rf"\bacqui(?:re|res|red|ring|sition of)\b(?:(?!\bby\b).)*{name}"
                      rf"|{name}.{{0,25}}\bacquired by\b|{name}.{{0,15}}\bshut(?:s|ting)? down\b", re.I)


def _owned(company: str) -> re.Pattern:
    """Matches a company's own page saying who owns it. The owner must be someone else."""
    name = re.escape(company)
    return re.compile(rf"\b{name}\b[^.!?]{{0,30}}(?:subsidiary of|now part of|has joined|acquired by) "
                      rf"(?!{name})[A-Z][^.!?]{{0,40}}")


def find_deals(company: str) -> dict:
    """The acquisition search the agent is told to do and sometimes skips. HN matches 'acquire' and
    'acquired' to different headlines, so run both."""
    with ThreadPoolExecutor(2) as pool:
        found = list(pool.map(search_news, (f"{company} acquired", f"{company} acquire")))
    return {"results": [hit for page in found for hit in page["results"]]}


def unresolved_deals(company: str, brief: dict, results: list[str]) -> list[str]:
    """Evidence in the tool results that contradicts a brief saying the company is independent."""
    if brief["status"] != "operating":
        return []
    bought, owned, seen = _bought(company), _owned(company), {}
    for result in map(json.loads, results):
        for hit in result.get("results", []):
            if bought.search(hit["title"] or ""):
                seen[hit["title"]] = f"{hit['date']}: {hit['title']} ({hit['source_url']})"
        page = owned.search(result.get("text", ""))
        if page:
            seen[page[0]] = f"{result['source_url']} says: {page[0]}"
    return list(seen.values())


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
    _tool("search_news", "Search Hacker News headlines. A headline must contain every word of the query, "
          "so use one to three words such as 'acme acquired'. No operators: site:, OR and quotes "
          "do not work. Good for funding, acquisitions and shutdowns, not for finding job boards.",
          {"query": TEXT}),
    _tool("fetch_page", "Fetch a public web page and return its visible text. Pages that render "
          "with JavaScript may come back nearly empty.", {"url": TEXT}),
    _tool("find_open_roles", "Look up a company's public job boards on Greenhouse, Ashby and Lever in "
          "one call, with the sales roles already counted. `board` is usually the company name or "
          "domain in lower case, for example 'acme'. Boards come back largest first. A smaller or "
          "empty board next to a larger one is usually left over from a move, so use the largest.",
          {"board": TEXT}),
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
FUNCTIONS = {f.__name__: f for f in (search_news, fetch_page, find_open_roles)}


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
