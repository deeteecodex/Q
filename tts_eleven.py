"""ElevenLabs voice (v4 Turbo) over plain HTTP streaming, plus the credit meter that guards the bill.

One finished sentence = one streamed request. The audio comes back as raw 16-bit PCM at 24 kHz
(the same rate Kokoro plays at), in chunks, while ElevenLabs is still generating the rest.

Nothing in here touches Qt: it is only ever called from the TtsWorker thread (and the small
warm-up thread), so there are no widgets or signals to worry about.
"""

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Iterator

import httpx
from dotenv import load_dotenv

# ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID come from the .env file next to this script.
load_dotenv(Path(__file__).parent / ".env")

# ---- Tunables: play with these ------------------------------------------
MODEL_ID = "eleven_v4_turbo"
OUTPUT_FORMAT = "pcm_24000"          # raw 16-bit mono PCM at 24 kHz
STABILITY = 0.5                      # lower = more range and more tag response, higher = steadier
SIMILARITY = 0.75
STYLE_TAG = "[deadpan][quick]"        # put in front of every sentence ("" = off). Tags are billed:
                                     # about 8 credits per sentence. Later: remix the voice instead.
MONTHLY_CREDIT_CAP = 10_000          # HARD STOP. 10,000 = my free monthly credits. At the cap Q
                                     # switches to Kokoro by itself, so my prepaid balance is never
                                     # touched. Each extra 10,000 credits is about $1 (arithmetic:
                                     # $0.04 per 1,000 characters at 0.4 credits per character).
CREDITS_PER_CHAR = 0.4               # only to ESTIMATE before a request; the real charge arrives in a header
WARM_AFTER_IDLE_S = 120              # wake the voice up on a real turn if it has been idle this long
REQUEST_TIMEOUT_S = 20.0
# --------------------------------------------------------------------------

USAGE_FILE = Path(__file__).parent / "data" / "voice_usage.json"   # its own file: state.json is rewritten elsewhere


class VoiceError(Exception):
    """kind = 'quota' (out of credits), 'fatal' (bad key or voice id: will not fix itself),
    or 'transient' (busy server, network hiccup: may work next time)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _classify(status: int, body: str) -> str:
    if "quota_exceeded" in body.lower():
        return "quota"                 # 401 with quota_exceeded = out of credits
    if status == 429 or status >= 500:
        return "transient"             # busy / too many concurrent requests / server trouble
    return "fatal"                     # 400, 401, 403, 404, 422: bad key, bad voice id, bad parameter


class UsageMeter:
    """Credits spent this calendar month, saved to disk so a restart does not forget them.
    (ElevenLabs resets on MY billing date, not on the 1st. If they differ, delete
    data/voice_usage.json on my billing day to reset this counter.)"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._month = ""
        self._credits = 0.0
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
            self._month = str(data.get("month", ""))
            self._credits = float(data.get("credits", 0.0))
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            pass
        self._roll_month()

    def _roll_month(self) -> None:
        now = datetime.now().strftime("%Y-%m")
        if self._month != now:
            self._month, self._credits = now, 0.0

    @property
    def credits(self) -> float:
        with self._lock:
            self._roll_month()
            return self._credits

    def add(self, credits: float) -> float:
        with self._lock:
            self._roll_month()
            self._credits += credits
            USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            USAGE_FILE.write_text(
                json.dumps({"month": self._month, "credits": round(self._credits, 1)}), encoding="utf-8"
            )
            return self._credits

    def set_credits(self, credits: float, exact: bool) -> float:
        """Take over the account's real count. exact=True (startup): use it as it is.
        exact=False (later: the account counter lags a little behind): only ever move up."""
        with self._lock:
            self._roll_month()
            self._credits = credits if exact else max(self._credits, credits)
            USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            USAGE_FILE.write_text(
                json.dumps({"month": self._month, "credits": round(self._credits, 1)}), encoding="utf-8"
            )
            return self._credits


class ElevenVoice:
    def __init__(self) -> None:
        self.api_key = (os.getenv("ELEVENLABS_API_KEY") or "").strip().strip("\"'")
        self.voice_id = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip().strip("\"'")
        self.meter = UsageMeter()
        self.last_cost = 0.0           # credits charged by the most recent request
        self._client: httpx.Client | None = None

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.voice_id)

    def open(self) -> None:
        # ONE client, reused: it keeps the connection open between sentences.
        self._client = httpx.Client(
            headers={"xi-api-key": self.api_key}, timeout=httpx.Timeout(REQUEST_TIMEOUT_S)
        )

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _payload(self, text: str, tagged: bool = True) -> str:
        return f"{STYLE_TAG} {text}" if (tagged and STYLE_TAG) else text

    def over_cap(self, text: str) -> bool:
        """Would speaking this sentence push us past the monthly cap?"""
        return self.meter.credits + len(self._payload(text)) * CREDITS_PER_CHAR > MONTHLY_CREDIT_CAP

    def stream(self, text: str, previous_text: str | None = None, tagged: bool = True) -> Iterator[bytes]:
        """Yield raw PCM chunks for one sentence. Raises VoiceError on any problem.
        The credits are counted the moment the response headers arrive: the `character-cost`
        header is the exact charge (we measured it against the quota counter)."""
        payload = self._payload(text, tagged)
        body = {
            "text": payload,
            "model_id": MODEL_ID,
            "voice_settings": {"stability": STABILITY, "similarity_boost": SIMILARITY},
        }
        if previous_text:
            body["previous_text"] = previous_text      # helps the voice flow from the last sentence
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}/stream"
        try:
            with self._client.stream("POST", url, params={"output_format": OUTPUT_FORMAT}, json=body) as resp:
                if resp.status_code != 200:
                    resp.read()
                    raise VoiceError(_classify(resp.status_code, resp.text),
                                     f"HTTP {resp.status_code}: {resp.text[:300]}")
                try:
                    cost = float(resp.headers.get("character-cost", ""))
                except ValueError:
                    cost = len(payload) * CREDITS_PER_CHAR   # header missing: use the estimate
                self.last_cost = cost
                self.meter.add(cost)
                for chunk in resp.iter_bytes():
                    yield chunk
        except httpx.HTTPError as exc:
            raise VoiceError("transient", f"{type(exc).__name__}: {exc}") from exc

    def sync_from_account(self, exact: bool = False) -> tuple[float, float] | None:
        """Ask ElevenLabs for the account's real usage (a free call) and make the meter agree with it.
        The account counts EVERYTHING (test scripts, the clips, the website), not just what Q sent.
        Returns (used, limit), or None if the answer could not be read."""
        try:
            resp = self._client.get("https://api.elevenlabs.io/v1/user/subscription")
            resp.raise_for_status()
            data = resp.json()
            used = float(data["character_count"])
            limit = float(data["character_limit"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            print(f"[voice] could not read the account counter ({exc!r}); using Q's own count")
            return None
        self.meter.set_credits(used, exact)
        return used, limit

    def warm(self) -> None:
        """A one-word request with the audio thrown away. Wakes the voice up on ElevenLabs' side
        (the first request after a quiet spell took 2 s in our test). Costs about 1 credit."""
        for _ in self.stream("Hm.", tagged=False):
            pass
