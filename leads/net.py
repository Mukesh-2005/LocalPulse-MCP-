"""Small, polite HTTP helpers: identifying User-Agent, capped retries, verified downloads."""
import json
import os
import pathlib
import shutil
import time
import urllib.error
import urllib.request

# No personal details in here. Set LEADS_USER_AGENT to add a contact address if a service asks for one.
USER_AGENT = os.environ.get("LEADS_USER_AGENT", "NeelankaraiLeads/0.1 (private research project)")
RETRY_WAITS = (5, 20)          # seconds; at most 3 attempts in total, never an open-ended loop


class FetchError(Exception):
    """A data source could not be fetched or read. Nothing should be imported."""


def _open(url, method="GET", timeout=60):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _retrying(fn, what):
    last = None
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504, 406):   # 406/429 = back off, per Overpass-style rules
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        if attempt < len(RETRY_WAITS):
            time.sleep(RETRY_WAITS[attempt])
    raise FetchError(f"{what} failed: {last}")


def get_json(url):
    def go():
        with _open(url) as r:
            return json.load(r)
    return _retrying(go, f"GET {url}")


def head(url):
    def go():
        with _open(url, "HEAD") as r:
            return dict(r.headers)
    return _retrying(go, f"HEAD {url}")


def download(url, dest):
    """Download to dest via a .part file; refuse a file whose size differs from Content-Length."""
    dest = pathlib.Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")

    def go():
        with _open(url, timeout=120) as r, open(tmp, "wb") as f:
            expected = int(r.headers.get("Content-Length") or 0)
            shutil.copyfileobj(r, f, 1 << 20)
        if expected and tmp.stat().st_size != expected:
            raise ConnectionError(f"incomplete download ({tmp.stat().st_size} of {expected} bytes)")
    try:
        _retrying(go, f"download {url}")
    except FetchError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest
