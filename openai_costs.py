"""openai_costs.py - what my OpenAI account has spent (and what is left), for the island's hover panel.

How it works:
* OpenAI has no endpoint for the remaining prepaid balance, but the Costs API (GET /v1/organization/costs) returns what
  I spent per day. It needs an ADMIN key (OPENAI_ADMIN_KEY in .env), not the normal API key. It sees the whole
  organization, so it also counts anything else on the account, not just Q.
* "Spent this month" = the sum of this calendar month's daily buckets (UTC, like OpenAI's own dashboard).
* Optional balance: put my last top-up in .env as  OPENAI_TOPUP_USD=20  and  OPENAI_TOPUP_DATE=2026-12-01.
  Balance = top-up minus everything spent from that date on. Both lines are needed; it is an estimate, and it
  drifts by whatever the account was charged that day before I topped up.
* Fetching runs on its own thread (never on the GUI thread), at most every REFRESH_S seconds, and the last good
  answer is cached in data/openai_costs.json so the panel has a number the moment it opens.
* The admin key is never printed.

Run  python openai_costs.py  to test it with no Q running (it prints the numbers, not the key).
"""

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except Exception:
    pass

URL = "https://api.openai.com/v1/organization/costs"
CACHE_FILE = Path(__file__).parent / "data" / "openai_costs.json"
REFRESH_S = 600.0        # fetch again only if the last answer is older than this
RETRY_S = 90.0           # after a failure, wait this long before trying again
MAX_DAYS = 180           # the API returns at most 180 daily buckets per page
TIMEOUT_S = 8.0

_lock = threading.Lock()
_state = {
    "ver": 0,                # bumped after every finished fetch (the island repaints when it changes)
    "month": "",             # "2026-12": which month spent_month belongs to
    "spent_month": None,     # USD spent this calendar month, or None = unknown
    "balance": None,         # USD left from the typed top-up, or None = not configured
    "topup": None,
    "fetched": 0.0,          # wall-clock time of the last good answer
    "tried": 0.0,            # wall-clock time of the last attempt (good or bad)
    "error": "",             # short text for the panel when the last attempt failed
    "busy": False,
}


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _load_cache() -> None:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if data.get("month") == _month_key():
            for k in ("month", "spent_month", "balance", "topup", "fetched"):
                _state[k] = data.get(k, _state[k])
    except Exception:
        pass


def _save_cache() -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        keep = {k: _state[k] for k in ("month", "spent_month", "balance", "topup", "fetched")}
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except Exception as exc:
        print(f"[costs] could not save the cache: {exc}")


def _topup() -> tuple[float | None, datetime | None]:
    """My typed top-up (USD) and the day it happened, from .env. Both must be valid, or there is no balance."""
    try:
        amount = float(os.getenv("OPENAI_TOPUP_USD", "").strip())
        day = datetime.strptime(os.getenv("OPENAI_TOPUP_DATE", "").strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return amount, day
    except Exception:
        return None, None


def _fetch() -> dict:
    """One round of requests. Returns the new numbers or {"error": short text}. Never raises."""
    key = os.getenv("OPENAI_ADMIN_KEY", "").strip()
    if not key:
        return {"error": "no admin key in .env"}
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    topup, since = _topup()
    start = min(month_start, since) if since else month_start
    oldest = (now - timedelta(days=MAX_DAYS - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start = max(start, oldest)
    params = {"start_time": int(start.timestamp()), "bucket_width": "1d", "limit": MAX_DAYS}
    headers = {"Authorization": f"Bearer {key}"}
    spent_month = spent_since = 0.0
    try:
        for _ in range(5):                                    # follow pages, but never loop forever
            r = httpx.get(URL, params=params, headers=headers, timeout=TIMEOUT_S)
            if r.status_code in (401, 403):
                return {"error": "admin key rejected"}
            if r.status_code == 404:
                return {"error": "costs endpoint not found"}
            if r.status_code == 429:
                return {"error": "rate limited"}
            r.raise_for_status()
            body = r.json()
            for bucket in body.get("data", []):
                b_start = float(bucket.get("start_time", 0))
                day_total = 0.0
                for res in bucket.get("results", []):
                    day_total += float((res.get("amount") or {}).get("value", 0) or 0)
                if b_start >= month_start.timestamp():
                    spent_month += day_total
                if since and b_start >= since.timestamp():
                    spent_since += day_total
            if body.get("has_more") and body.get("next_page"):
                params["page"] = body["next_page"]
            else:
                break
    except httpx.HTTPStatusError as exc:
        return {"error": f"HTTP {exc.response.status_code}"}
    except httpx.HTTPError:
        return {"error": "offline"}
    except Exception as exc:
        return {"error": f"unreadable answer ({type(exc).__name__})"}
    balance = max(0.0, topup - spent_since) if (topup is not None and since) else None
    return {"spent_month": spent_month, "balance": balance, "topup": topup if since else None}


def _worker() -> None:
    result = _fetch()
    with _lock:
        _state["tried"] = time.time()
        if "error" in result:
            _state["error"] = result["error"]
            print(f"[costs] {result['error']}")
        else:
            _state.update(result)
            _state["month"] = _month_key()
            _state["fetched"] = time.time()
            _state["error"] = ""
            print(f"[costs] spent this month ${result['spent_month']:.2f}"
                  + (f", about ${result['balance']:.2f} left" if result["balance"] is not None else ""))
            _save_cache()
        _state["busy"] = False
        _state["ver"] += 1


def refresh_async(force: bool = False) -> None:
    """Start a fetch on its own thread unless one is running or the last answer is still fresh. Cheap to call often."""
    now = time.time()
    with _lock:
        if _state["busy"]:
            return
        if not force:
            fresh = _state["month"] == _month_key() and now - _state["fetched"] < REFRESH_S
            failed_recently = _state["error"] and now - _state["tried"] < RETRY_S
            if fresh or failed_recently:
                return
        _state["busy"] = True
    threading.Thread(target=_worker, name="openai-costs", daemon=True).start()


def snapshot() -> dict:
    """A copy of the current numbers (safe to read from the GUI thread). A number from an older month reads as unknown."""
    with _lock:
        snap = dict(_state)
    if snap["month"] != _month_key():
        snap["spent_month"] = snap["balance"] = None
    return snap


_load_cache()


if __name__ == "__main__":
    refresh_async(force=True)
    for _ in range(100):
        time.sleep(0.1)
        if not snapshot()["busy"]:
            break
    s = snapshot()
    print("spent this month:", None if s["spent_month"] is None else f"${s['spent_month']:.2f}")
    print("balance:", "not configured (set OPENAI_TOPUP_USD and OPENAI_TOPUP_DATE)" if s["balance"] is None else f"${s['balance']:.2f}")
    print("error:", s["error"] or "none")
