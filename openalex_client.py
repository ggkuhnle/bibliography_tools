"""Shared OpenAlex HTTP helpers used by bibliometrics.py and
make_influence_report.py, so politeness settings live in one place."""

import logging
import os
import sys
import time
from pathlib import Path

import requests

MAILTO    = "ggkuhnle@googlemail.com"
API_BASE  = "https://api.openalex.org"
WORKS_URL = f"{API_BASE}/works"
PAGE_SIZE = 200          # OpenAlex max per-cursor page

_log = logging.getLogger("openalex")


def _load_api_key():
    """OPENALEX_API_KEY from the environment, else from .env beside this file.

    OpenAlex requires a free key for cursor paging past the first page
    (https://openalex.org/settings/api).
    """
    key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if key:
        return key
    env_file = Path(__file__).with_name(".env")
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "OPENALEX_API_KEY":
                return value.strip().strip("\"'")
    return ""


API_KEY = _load_api_key()


def apply_config_arg(argv=None):
    """Honour `--config PATH` (or `--config=PATH`) on the command line.

    Exports the choice as BIB_CONFIG, which every script's config loader checks
    before config.json — so scripts launched as subprocesses use it too. Call it
    before the first config is read.
    """
    argv = sys.argv if argv is None else argv
    for i, arg in enumerate(argv):
        if arg == "--config" and i + 1 < len(argv):
            path = argv[i + 1]
        elif arg.startswith("--config="):
            path = arg.split("=", 1)[1]
        else:
            continue
        if not os.path.isfile(path):
            sys.exit(f"--config: no such file: {path}")
        os.environ["BIB_CONFIG"] = os.path.abspath(path)
        return


def polite_get(url, params, *, session=None, mailto=MAILTO, retries=5,
               timeout=20, rate_wait=30, err_backoff=2.0, on_quota=None):
    """GET with retries against the OpenAlex API.

    429s honour the Retry-After header (capped at 120 s) and otherwise wait
    rate_wait × attempt (capped at 600 s). Other request errors back off
    exponentially (err_backoff ** attempt). Raises after `retries` failures
    instead of returning empty data.

    on_quota(retry_after_seconds) is called when Retry-After exceeds 600 s,
    which signals the daily quota reset — callers can checkpoint and exit.
    """
    getter = session.get if session is not None else requests.get
    if not API_KEY:
        raise RuntimeError(
            "OPENALEX_API_KEY not set. Get a free key at "
            "https://openalex.org/settings/api and add it to .env "
            "(OPENALEX_API_KEY=...) or export it.")
    params = {**params, "mailto": mailto, "api_key": API_KEY}
    for attempt in range(1, retries + 1):
        try:
            resp = getter(url, params=params, timeout=timeout)
            if resp.status_code == 429:
                ra_raw = resp.headers.get("Retry-After", "")
                retry_after = int(ra_raw) if ra_raw.isdigit() else 0
                if retry_after > 600 and on_quota is not None:
                    on_quota(retry_after)
                if attempt == retries:
                    resp.raise_for_status()
                wait = (min(retry_after, 120) if retry_after
                        else min(rate_wait * attempt, 600))
                _log.warning("Rate-limited (429); waiting %.0fs before retry %d/%d",
                             wait, attempt, retries)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            status = getattr(exc.response, "status_code", 0) if isinstance(exc, requests.HTTPError) else 0
            if 400 <= status < 500 and status != 429:
                raise  # definitive client error (404 etc.) — retrying cannot help
            if attempt == retries:
                raise
            wait = err_backoff ** attempt
            _log.warning("Request error: %s — retry %d/%d in %.0fs",
                         exc, attempt, retries, wait)
            time.sleep(wait)
    raise RuntimeError("Exhausted retries")  # unreachable, but satisfies type checkers
