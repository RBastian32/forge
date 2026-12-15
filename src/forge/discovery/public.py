"""Public research: find and fetch public pages for a topic, within bounds.

Nothing here runs unless a person asks for it. By default an investigation
reads the folder it was given and sends nothing. Public research is a separate
step with its own rules:

- *What leaves the machine.* Only search queries, and only ones built from a
  text a person has cleared: a topic they typed as public (``--topic``), or the
  queries a preview showed them, approved by its code. A raw request is never
  sent. A text that holds something that looks like a path, a file, an
  address, a key or a long number is refused as a whole. Nothing from a
  sample, from a document or from a page that came back is ever put into a
  query, and no credential, cookie or proxy setting is used.
- *Where it goes.* Two public services that need no account, on a fixed list of
  hosts (``HOSTS``): an encyclopedia's search and page text, and a code host's
  repository search and README. Every address is built here from a checked id
  or name, and is checked against the list again before it is sent. A link
  inside a result or a page is never followed.
- *How much.* A number of queries, a number of sources, a size for each page,
  and one clock for the whole step. No model is used, so it costs nothing but
  the requests.
- *What comes back* is untrusted text. It is cut to size, saved as a document
  with its address, the date it was fetched and the date the source says it
  last changed, and from there on treated like any saved document: searched,
  quoted, never acted on. A page is a lead to follow up, not an authority.

A run is saved as a *capture*: the pages and a manifest with every query, what
each search returned (results, no matches, or a failure and why) and a hash of
every page. ``load`` reads a capture back without any network, and refuses one
whose pages no longer match their hashes. A report made from a capture says
that it is a recording and when it was made.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge.discovery import research, triage
from forge.discovery.words import SMALL
from forge.records import now_iso, write_json_atomic

FORMAT = "forge-public-capture/1"
MANIFEST = "capture.json"
HOSTS = ("en.wikipedia.org", "api.github.com")
AGENT = "forge-discovery (public research; keyless; no contact address)"
MAX_QUERIES, MOST_QUERIES = 4, 8
MAX_SOURCES, MOST_SOURCES = 6, 12
SECONDS, MOST_SECONDS = 20.0, 60.0
PER_REQUEST = 8.0
# Results taken from one search, the size of one page that is kept, and of one answer.
MAX_RESULTS = 3
MAX_PAGE = 80_000
MAX_ANSWER = 1_500_000
# Every page together stays well inside what a collection may hold.
MAX_PASSAGES = 2500
MAX_WORDS = 6
CHUNK = 3
PREFIX = "public/"

Send = Callable[[str, dict[str, str], float, int], bytes]


class Refused(Exception):
    """Public research cannot start: nothing was sent."""


class Failure(Exception):
    """One request gave no usable answer. The others go on."""


# ---- what may leave -----------------------------------------------------------------------

_PRIVATE = (
    ("address", re.compile(r"https?://|\bwww\.|\S+@\S+\.\S+|\b\d{1,3}(?:\.\d{1,3}){3}\b", re.I)),
    ("path", re.compile(r"[/\\]")),
    (
        "file",
        re.compile(
            r"\b[\w-]+\.(?:csv|tsv|json|txt|md|py|xlsx?|docx?|pdf|log|db|sqlite|ya?ml|env|pem"
            r"|key|ini|cfg|toml|zip)\b",
            re.I,
        ),
    ),
    (
        "key",
        re.compile(
            r"\b(?:sk|pk|ghp|gho|ghs|xox[abp])[-_][\w-]{8,}|\bAKIA[0-9A-Z]{8,}"
            # A word that announces a credential: what follows is not looked at.
            r"|(?<![A-Za-z])(?:authorization|bearer|password|passwd|passphrase|secret|token"
            r"|(?:access|auth|refresh|session|id)[ _-]?token|client[ _-]?secret"
            r"|(?:private|api|access)[ _-]?key|credentials?)(?![A-Za-z])"
            # Arbitrary prefixes and compound labels are common in assignments.
            r"|\b[\w-]*(?:secret|password|passwd|token|privatekey|accesskey|apikey|credential)"
            r"[\w-]*[\s\"'“”‘’`]*[:=]"
            r"|BEGIN [A-Z ]*PRIVATE KEY",
            re.I,
        ),
    ),
    ("number", re.compile(r"\d[\d\s-]{5,}\d")),
)
_LONG = re.compile(r"[A-Za-z0-9_+/=-]{20,}")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'’+#-]*|\d{1,4}\b")
_NAMED = re.compile(r"[A-Z][\w'’-]*(?:\s+(?:[A-Z][\w'’-]*|\d{1,4}))+")


def private(text: str) -> str:
    """Why this text may not be turned into queries, or ""."""
    # What was found is never repeated, not even here: a message ends up in
    # logs, and one kind of private thing can stand inside another.
    for why, pattern in _PRIVATE:
        if pattern.search(text):
            if why == "key":
                return "it holds something that looks like a key, a password or a word for one"
            return f"it holds something that looks like a {why}"
    for token in _LONG.findall(text):
        if any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
            return "it holds a long run of letters and digits that looks like a key"
    if not text.isprintable() and any(not c.isprintable() and c not in "\n\t" for c in text):
        return "it holds characters that cannot be printed"
    return ""


def _runs(sentence: str, anchor: str, request: bool) -> list[str]:
    """The runs of words that carry meaning in one sentence, as written, in
    pieces of at most ``CHUNK`` words. In a request, the word that opens a
    longer sentence is usually its verb ("Track ...") and is left out."""
    rest = sentence.replace(anchor, " , ") if anchor else sentence
    opening = sentence.split()[0] if request and len(sentence.split()) > 3 else ""
    runs: list[list[str]] = [[]]
    for piece in re.findall(r"[A-Za-z0-9'’+#-]+|[^\sA-Za-z0-9'’+#-]", rest):
        word = _WORD.fullmatch(piece)
        if not word or piece.casefold() in SMALL or len(piece) < 3 or piece == opening:
            opening = ""
            runs.append([])
        else:
            runs[-1].append(piece.casefold())
    out = []
    for run in runs:
        for start in range(0, len(run), CHUNK):
            out.append(" ".join(run[start : start + CHUNK]))
    return [chunk for chunk in out if chunk]


def subject(text: str) -> str:
    """What the text names: its longest run of capitalised words, or nothing."""
    sentences = triage._sentences(text)
    named = [found.group() for s in sentences for found in _NAMED.finditer(s)]
    anchor = max(named, key=lambda n: (len(n.split()), -named.index(n)), default="")
    return " ".join(anchor.split()[:MAX_WORDS])


def queries(text: str, most: int = MAX_QUERIES, request: bool = True) -> list[str]:
    """The search queries for ``text``: the thing it names, alone and then with
    each run of its other words. Built from its words and nothing else.
    ``request`` says that the text is a request in sentences, not a topic."""
    wrong = private(text)
    if wrong:
        raise Refused(
            f"Nothing was sent. The text cannot be searched for as it is: {wrong}. Give the "
            'public subject in a few plain words with --topic "<words>".'
        )
    sentences = triage._sentences(text)
    anchor = subject(text)
    found: list[str] = [anchor] if anchor else []
    chunks = [chunk for sentence in sentences for chunk in _runs(sentence, anchor, request)]
    if not anchor and chunks:
        # Nothing is named: the first query is the opening words together.
        found.append(" ".join(" ".join(chunks).split()[:MAX_WORDS]))
    for chunk in chunks:
        query = f"{anchor} {chunk}".strip()
        if len(query.split()) <= MAX_WORDS and query.casefold() not in {
            q.casefold() for q in found
        }:
            found.append(query)
    found = [q for q in found if q][:most]
    if not found:
        raise Refused(
            "Nothing was sent: the text holds no words to search for. Give the public subject "
            'with --topic "<words>".'
        )
    if request and any(
        _WORD.findall(q.casefold()) == _WORD.findall(text.casefold()) for q in found
    ):
        raise Refused(
            "Nothing was sent. A query would include the entire request. "
            "Give the public words explicitly with --topic."
        )
    return found


def code(found: list[str]) -> str:
    """A short code for exactly these queries, in this order."""
    return hashlib.sha256("\n".join(found).encode()).hexdigest()[:8]


def limits_problem(limits: dict[str, Any]) -> str:
    """Why these limits cannot be used, or ""."""
    known = {
        "max_queries": (1, MOST_QUERIES, "--max-queries"),
        "max_sources": (1, MOST_SOURCES, "--max-sources"),
        "seconds": (1, MOST_SECONDS, "--research-seconds"),
    }
    for key, value in limits.items():
        if key not in known:
            return f"unknown limit {key}"
        low, high, flag = known[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not low <= value <= high
        ):
            return (
                f"Public research stays small: {flag} takes {low} to {high:g}"
                f"{' seconds' if key == 'seconds' else ''}."
            )
    return ""


def preview(found: list[str], basis: str, limits: dict[str, Any]) -> str:
    """What would be sent, for the person to read before anything is."""
    sources = limits.get("max_sources", MAX_SOURCES)
    seconds = limits.get("seconds", SECONDS)
    lines = [
        "Public research, preview. Nothing was sent.",
        "",
        f"These {len(found)} search queries were built from {basis}, and from nothing else:",
        *(f"  {n}. {query}" for n, query in enumerate(found, 1)),
        "",
        f"Each would go to: {', '.join(HOSTS)} (public, no account, no credentials).",
        f"At most {sources} pages would be fetched, within {seconds:g} s in all. No model is "
        "used: the cost is $0.00.",
        "",
        "Read the queries. If one of them holds something that should not leave this machine, "
        'do not send them: give the public subject yourself with --topic "<words>".',
        f"To send exactly these: --research public --approve {code(found)}",
    ]
    return "\n".join(lines)


# ---- the network ----------------------------------------------------------------------------


def allowed(url: str) -> bool:
    """Whether this address is one of the public services, over https, and nothing else."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.netloc in HOSTS
        and parts.hostname in HOSTS
        and not parts.username
        and not parts.fragment
    )


class _Stay(urllib.request.HTTPRedirectHandler):
    """No redirect is followed. One that leaves the list must not be, and one
    that stays on it would be a request that nothing here counted, after a body
    that the library reads without a bound."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        where = "to another page" if allowed(newurl) else "off the list of public hosts"
        raise Failure(f"a redirect {where} was not followed")


def _read(answer: Any, limit: int, until: float, clock: Callable[[], float]) -> bytes:
    """The body, one piece at a time as it arrives, and never past the size or
    the time allowed: an answer that trickles in is cut off."""
    data = bytearray()
    while True:
        chunk = answer.read1(65536)
        if clock() > until:
            raise Failure("timed out")
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > limit:
            raise Failure(f"the answer is larger than {limit // 1000} kB")


def fetch(url: str, headers: dict[str, str], timeout: float, limit: int) -> bytes:
    """One GET, given up at ``timeout`` seconds whatever the connection is
    doing: a socket's own timeout only counts silence, and a peer that sends a
    little now and then would never trip it. The request runs beside this
    thread, and when the time is up it is left behind."""
    box: list[Any] = []

    def work() -> None:
        try:
            box.append(_fetch(url, headers, timeout, limit))
        except BaseException as exc:
            box.append(exc)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout + 0.25)
    if not box:
        raise Failure("timed out")
    if isinstance(box[0], BaseException):
        raise box[0]
    return bytes(box[0])


def _fetch(url: str, headers: dict[str, str], timeout: float, limit: int) -> bytes:
    """No proxy from the environment, no cookies, no credentials."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay())
    request = urllib.request.Request(url, headers=headers, method="GET")
    until = time.monotonic() + timeout
    try:
        with opener.open(request, timeout=timeout) as answer:
            return _read(answer, limit, until, time.monotonic)
    except urllib.error.HTTPError as exc:
        raise Failure(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise Failure(f"no answer ({str(reason)[:80] or type(exc).__name__})") from exc


class _Session:
    """Every request of one run goes through here: checked, counted, on one clock."""

    def __init__(self, send: Send, deadline: float, clock: Callable[[], float]) -> None:
        self.send, self.deadline, self.clock = send, deadline, clock
        self.requests = self.bytes = 0

    def left(self) -> float:
        return self.deadline - self.clock()

    def get(self, url: str, accept: str, limit: int = MAX_ANSWER) -> bytes:
        if not allowed(url):
            raise Failure("not an address on the list of public hosts")
        left = self.left()
        if left <= 0:
            raise TimeoutError
        self.requests += 1
        data = self.send(
            url, {"User-Agent": AGENT, "Accept": accept}, min(left, PER_REQUEST), limit
        )
        if not isinstance(data, bytes) or len(data) > limit:
            raise Failure("the answer is too large or not bytes")
        self.bytes += len(data)
        return data

    def json(self, url: str, accept: str = "application/json") -> dict[str, Any]:
        try:
            data = json.loads(self.get(url, accept).decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise Failure("the answer could not be read") from exc
        if not isinstance(data, dict):
            raise Failure("the answer could not be read")
        return data


def _day(value: Any) -> str:
    found = re.match(r"\d{4}-\d{2}-\d{2}", value) if isinstance(value, str) else None
    return found.group() if found else ""


def _line(value: Any, limit: int = 200) -> str:
    text = value if isinstance(value, str) else ""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:60] or "page"


# ---- the two services -------------------------------------------------------------------------
#
# A candidate is what a search returned, reduced to what was checked: an id or
# a name that fits a pattern. A page is built from that and from nothing else.

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.-]{1,100}")


def _wikipedia_search(web: _Session, query: str) -> tuple[list[dict[str, Any]], list[str]]:
    asked = urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": MAX_RESULTS,
            "format": "json",
            "formatversion": 2,
        }
    )
    data = web.json(f"https://en.wikipedia.org/w/api.php?{asked}")
    rows = (data.get("query") or {}).get("search") if isinstance(data.get("query"), dict) else None
    found, odd = [], []
    for row in rows[:MAX_RESULTS] if isinstance(rows, list) else []:
        ident = row.get("pageid") if isinstance(row, dict) else None
        if isinstance(ident, int) and not isinstance(ident, bool) and 0 < ident < 10**12:
            found.append({"key": f"wikipedia:{ident}", "id": ident})
        else:
            odd.append("not a page id")
    return found[:MAX_RESULTS], odd


def _wikipedia_page(web: _Session, candidate: dict[str, Any]) -> dict[str, Any]:
    asked = urllib.parse.urlencode(
        {
            "action": "query",
            "prop": "extracts|revisions|info",
            "explaintext": 1,
            "exsectionformat": "plain",
            "rvprop": "timestamp",
            "inprop": "url",
            "pageids": candidate["id"],
            "format": "json",
            "formatversion": 2,
        }
    )
    data = web.json(f"https://en.wikipedia.org/w/api.php?{asked}")
    pages = (data.get("query") or {}).get("pages") if isinstance(data.get("query"), dict) else None
    page = pages[0] if isinstance(pages, list) and pages and isinstance(pages[0], dict) else {}
    text = page.get("extract")
    if not isinstance(text, str) or not text.strip():
        raise Failure("the page has no text")
    title = _line(page.get("title")) or f"page {candidate['id']}"
    revisions = page.get("revisions")
    stamp = revisions[0].get("timestamp") if isinstance(revisions, list) and revisions else ""
    # The address is built here: what the answer calls its address is not used.
    address = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
    return {
        "name": f"wikipedia-{_slug(title)}.md",
        "title": f"{title} (Wikipedia)",
        "url": address,
        "modified": _day(stamp),
        "text": text,
    }


def _github_search(web: _Session, query: str) -> tuple[list[dict[str, Any]], list[str]]:
    asked = urllib.parse.urlencode({"q": query, "per_page": MAX_RESULTS})
    data = web.json(
        f"https://api.github.com/search/repositories?{asked}", "application/vnd.github+json"
    )
    rows = data.get("items")
    found, odd = [], []
    # Only as many entries as were asked for are looked at, whatever came back.
    for row in rows[:MAX_RESULTS] if isinstance(rows, list) else []:
        name = row.get("full_name") if isinstance(row, dict) else None
        if isinstance(name, str) and _REPO.fullmatch(name) and ".." not in name:
            found.append(
                {
                    "key": f"github:{name.casefold()}",
                    "id": name,
                    "pushed": _day(row.get("pushed_at")),
                }
            )
        else:
            odd.append("not a repository name")
    return found[:MAX_RESULTS], odd


def _github_page(web: _Session, candidate: dict[str, Any]) -> dict[str, Any]:
    name = candidate["id"]
    data = web.get(f"https://api.github.com/repos/{name}/readme", "application/vnd.github.raw+json")
    text = data.decode("utf-8", errors="replace")
    if not text.strip():
        raise Failure("the README is empty")
    return {
        "name": f"github-{_slug(name)}-readme.md",
        "title": f"{name} README (GitHub)",
        "url": f"https://github.com/{name}",
        "modified": candidate.get("pushed", ""),
        "repository_push": True,
        "text": text,
    }


PROVIDERS: dict[str, dict[str, Any]] = {
    "wikipedia": {
        "host": "en.wikipedia.org",
        "search": _wikipedia_search,
        "page": _wikipedia_page,
        "standing": "a lead: an encyclopedia article that anyone can edit",
        "changed": "the article last changed",
    },
    "github": {
        "host": "api.github.com",
        "search": _github_search,
        "page": _github_page,
        "standing": "a lead: a repository's own description of itself (its README)",
        "changed": "the repository last changed",
    },
}


def _document(page: dict[str, Any], today: str) -> tuple[bytes, bool]:
    """The page as a saved document: what it is and where it is from, then its
    text, cut to size. The text cannot add to the lines above it."""
    lines = []
    size = 0
    cut = False
    for raw in page["text"].replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = "".join(c if c.isprintable() or c == "\t" else " " for c in raw).rstrip()
        if len(line) > 2000:
            cut = True
            line = line[:2000]
        if size + len(line.encode()) + 1 > MAX_PAGE:
            cut = True
            break
        size += len(line.encode()) + 1
        lines.append(line)
    head = [f"Title: {_line(page['title'])}", f"Source: {page['url']}", f"Retrieved: {today}"]
    if page["modified"]:
        field = "Repository pushed" if page.get("repository_push") else "Modified"
        head.append(f"{field}: {page['modified']}")
    return ("\n".join([*head, "", *lines]).rstrip() + "\n").encode(), cut


def gather(
    found: list[str],
    *,
    transport: Send | None = None,
    max_sources: int = MAX_SOURCES,
    seconds: float = SECONDS,
    say: Callable[[str], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    today: str = "",
    basis: str = "topic",
    subject: str = "",
) -> dict[str, Any]:
    """Search for each query at each service and fetch the pages found, within
    the limits. Returns the capture: the manifest, with the pages under "files"."""
    tell = say or (lambda line: None)
    today = today or time.strftime("%Y-%m-%d")
    began = clock()
    web = _Session(fetch if transport is None else transport, began + seconds, clock)
    tell(
        f"Public research: {len(found)} quer{'y' if len(found) == 1 else 'ies'} to "
        f"{', '.join(HOSTS)}; at most {max_sources} pages, {seconds:g} s in all."
    )
    searches: list[dict[str, Any]] = []
    ranked: list[list[tuple[str, str, dict[str, Any]]]] = []
    skipped: list[dict[str, str]] = []
    for query in found:
        for name, provider in PROVIDERS.items():
            row = {
                "provider": name,
                "host": provider["host"],
                "query": query,
                "status": "ok",
                "why": "",
                "results": 0,
                "seconds": 0.0,
            }
            start = clock()
            candidates: list[dict[str, Any]] = []
            try:
                candidates, odd = provider["search"](web, query)
                skipped += [{"what": f"a result of {name} for “{query}”", "why": w} for w in odd]
                row["results"] = len(candidates)
                if not candidates:
                    row["status"] = "no_matches"
            except TimeoutError:
                row.update(status="not_sent", why="the time limit for public research was reached")
            except Failure as exc:
                row.update(status="failed", why=str(exc))
            row["seconds"] = round(max(0.0, clock() - start), 3)
            searches.append(row)
            ranked.append([(name, query, c) for c in candidates])
            said = {
                "ok": f"{row['results']} result{'' if row['results'] == 1 else 's'}",
                "no_matches": "no matches",
                "failed": f"failed ({row['why']})",
                "not_sent": "not sent (time limit)",
            }[row["status"]]
            tell(f"  {provider['host']} · “{query}”: {said}")
    # The first result of every search, then the second: no one query fills the list.
    order = [row[rank] for rank in range(MAX_RESULTS) for row in ranked if rank < len(row)]
    files: dict[str, bytes] = {}
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    passages = 0
    asked = 0
    for name, query, candidate in order:
        if candidate["key"] in seen:
            continue
        seen.add(candidate["key"])
        what = f"{name} {candidate['id']}"
        # The limit is on pages asked for: one that fails has used its turn.
        if asked >= max_sources:
            skipped.append({"what": what, "why": f"over the source limit of {max_sources}"})
            continue
        asked += 1
        try:
            page = PROVIDERS[name]["page"](web, candidate)
        except TimeoutError:
            skipped.append({"what": what, "why": "the time limit for public research was reached"})
            continue
        except Failure as exc:
            skipped.append({"what": what, "why": f"failed ({exc})"})
            continue
        data, cut = _document(page, today)
        file = page["name"]
        if file in files:
            skipped.append({"what": what, "why": "the same page as another result"})
            continue
        count = research.passages(file, data)
        if passages + count > MAX_PASSAGES:
            skipped.append({"what": what, "why": "the pages kept are already as much as is read"})
            continue
        passages += count
        files[file] = data
        sources.append(
            {
                "file": file,
                "provider": name,
                "standing": PROVIDERS[name]["standing"],
                "changed": PROVIDERS[name]["changed"],
                "title": _line(page["title"]),
                "url": page["url"],
                "retrieved": today,
                "modified": page["modified"],
                "query": query,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "truncated": cut,
                # A page that shares words and never names the subject is kept
                # (the subject may be abbreviated in it) and marked.
                "names_subject": not subject
                or subject.casefold()
                in " ".join(data.decode("utf-8", "replace").split()).casefold(),
            }
        )
        tell(f"  fetched {page['url']}" + (" (cut to size)" if cut else ""))
    return {
        "format": FORMAT,
        # Only this module's own connection is a live search. Answers from a
        # transport somebody passed in may be recorded or made up.
        "mode": "live" if transport is None else "supplied",
        "basis": basis,
        "subject": subject,
        "at": now_iso(),
        "date": today,
        "queries": list(found),
        "hosts": list(HOSTS),
        "searches": searches,
        "sources": sources,
        "skipped": skipped[:40],
        "limits": {"max_queries": len(found), "max_sources": max_sources, "seconds": seconds},
        "requests": web.requests,
        "bytes": web.bytes,
        "seconds": round(max(0.0, clock() - began), 3),
        "cost_usd": 0.0,
        "model": False,
        "capture": "",
        "files": files,
    }


# ---- a capture on disk -------------------------------------------------------------------------


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
STATUSES = ("ok", "no_matches", "failed", "not_sent")
SOURCE_FIELDS = (
    "file",
    "provider",
    "standing",
    "changed",
    "title",
    "url",
    "retrieved",
    "modified",
    "query",
    "sha256",
)


def manifest(capture: dict[str, Any]) -> dict[str, Any]:
    """The capture without its pages: what a record keeps."""
    return {key: value for key, value in capture.items() if key != "files"}


def save(capture: dict[str, Any], folder: Path) -> Path:
    folder.mkdir(parents=True)
    for name, data in capture["files"].items():
        (folder / name).write_bytes(data)
    capture["capture"] = str(folder)
    write_json_atomic(folder / MANIFEST, manifest(capture))
    return folder


def load(folder: Path) -> dict[str, Any]:
    """A capture read back, with nothing fetched. Refused when it is not one,
    or when a page is not what was recorded."""
    try:
        files = research.read(folder)
    except research.CollectionError as exc:
        raise Refused(f"The recording cannot be used: {exc}") from exc
    try:
        data = json.loads(files.get(MANIFEST, b"").decode("utf-8"))
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError
        sources = data["sources"]
        listed = {str(s["file"]): str(s["sha256"]) for s in sources}
        for key in ("queries", "searches", "skipped", "hosts"):
            if not isinstance(data[key], list):
                raise ValueError
        numbers = [data["limits"][key] for key in ("max_queries", "max_sources", "seconds")]
        numbers += [data[key] for key in ("requests", "bytes", "seconds")]
        if any(isinstance(n, bool) or not isinstance(n, int | float) for n in numbers):
            raise ValueError
        if any(host not in HOSTS for host in data["hosts"]) or not _DATE.fullmatch(data["date"]):
            raise ValueError
        if not all(isinstance(query, str) and not private(query) for query in data["queries"]):
            raise ValueError
        for source in sources:
            for key in SOURCE_FIELDS:
                if not isinstance(source[key], str) or "\n" in source[key]:
                    raise ValueError
            if not isinstance(source["truncated"], bool) or not isinstance(source["bytes"], int):
                raise ValueError
            if source["provider"] not in PROVIDERS or not _DATE.fullmatch(source["retrieved"]):
                raise ValueError
            if source["modified"] and not _DATE.fullmatch(source["modified"]):
                raise ValueError
            given = PROVIDERS[source["provider"]]
            if (source["standing"], source["changed"]) != (given["standing"], given["changed"]):
                raise ValueError
            if not allowed(source["url"].replace("//github.com/", "//api.github.com/")):
                raise ValueError
        for row in data["searches"]:
            for key in ("provider", "host", "query", "status", "why"):
                if not isinstance(row[key], str) or "\n" in row[key]:
                    raise ValueError
            if row["host"] not in HOSTS or row["status"] not in STATUSES:
                raise ValueError
            if isinstance(row["results"], bool) or not isinstance(row["results"], int):
                raise ValueError
        for row in data["skipped"]:
            if not isinstance(row["what"], str) or not isinstance(row["why"], str):
                raise ValueError
        if not isinstance(data["basis"], str) or len(listed) != len(sources):
            raise ValueError
        date = str(data["date"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise Refused(
            f"{folder.name or folder} is not a recording of public research (no readable "
            f"{MANIFEST})."
        ) from exc
    for name, digest in listed.items():
        if name not in files or hashlib.sha256(files[name]).hexdigest() != digest:
            raise Refused(
                f"The recording was changed since it was made: {name} is not the page that was "
                "recorded. Nothing was read from it."
            )
    return {
        **data,
        "mode": "replay",
        "recorded": date,
        "capture": str(folder),
        "files": {name: files[name] for name in listed},
    }


def label(found: dict[str, Any], capture: dict[str, Any] | None) -> None:
    """Say of each document that was searched what it is: a lead that was
    fetched, or a document the person saved."""
    about = {PREFIX + s["file"]: s for s in (capture or {}).get("sources", [])}
    for doc in found["docs"]:
        source = about.get(doc["file"])
        doc["standing"] = source["standing"] if source else ""
        doc["changed"] = source["changed"] if source else ""
    if capture is None:
        return
    hosts = ", ".join(capture["hosts"])
    count = len(capture["sources"])
    pages = f"{count} page{'' if count == 1 else 's'}"
    if capture["mode"] == "replay":
        found["not_searched"] = (
            f"Nothing was fetched in this run. The public pages are a recording made on "
            f"{capture['recorded']} ({pages} from {hosts}); they may have changed since."
        )
    elif capture["mode"] != "live":
        found["not_searched"] = (
            f"The answers to the public search came from a transport the caller supplied, not "
            f"from forge's own connection ({pages}, said to be from {hosts}). Whether they were "
            "fetched now is not known here."
        )
    else:
        found["not_searched"] = (
            f"Public sources were searched live on {capture['date']}: {pages} from {hosts}, with "
            "the queries listed under Public research. Nothing else on the web was read."
        )
    found["not_searched"] += (
        " This is not a comprehensive search: two services, a handful of queries, and matching "
        "by shared words. Each page is a lead to follow up, not an authority."
    )


def summary(capture: dict[str, Any]) -> str:
    by: dict[str, int] = {}
    for row in capture["searches"]:
        by[row["status"]] = by.get(row["status"], 0) + 1
    parts = [
        f"{by[key]} {word}"
        for key, word in (
            ("ok", "with results"),
            ("no_matches", "with no matches"),
            ("failed", "failed"),
            ("not_sent", "not sent"),
        )
        if by.get(key)
    ]
    pages = len(capture["sources"])
    return (
        f"Public research: {len(capture['searches'])} searches ({', '.join(parts) or 'none'}), "
        f"{pages} page{'' if pages == 1 else 's'} kept, {capture['requests']} requests in "
        f"{capture['seconds']:.1f} s, $0.00 (no model)."
    )
