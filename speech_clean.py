"""speech_clean.py - make the model's text safe to read aloud, and pull the cited links out of a search reply.

After a web search the model writes links and citation marks into its text, even when the prompt says not
to (search_check.py showed it: "([apnews.com](https://...))" at the end of the answer). The voice would
read that out letter by letter. So speakable() runs on EVERY sentence: nothing has to "detect" a search.

The links themselves are NOT parsed out of the text. They come from the structured annotations of the
response (citations()), which is where the model puts the real, complete URLs.

Run  python speech_clean.py  to check it offline (no API, free). The test strings are real replies.
"""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_CITATION = re.compile(r"\s*\(\s*\[[^\]]*\]\([^)]*\)\s*\)")     # ([apnews.com](https://...))
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")                 # [label](https://...)
_LINK_TAIL = re.compile(r"\]\([^)]*\)")                         # the tail of a link that a sentence cut split in two
_URL = re.compile(r"(?:https?://|www\.)\S+")
_CITE_MARK = re.compile("\u3010[^\u3011]*\u3011")              # the 【...】 citation marks some models write
_DOMAIN = re.compile(r"(?:www\.)?[\w-]+(?:\.[\w-]+)+")          # "apnews.com": a label that is only a site name


def _link_label(match: re.Match) -> str:
    label = match.group(1).strip()
    return "" if _DOMAIN.fullmatch(label) else label           # keep words, drop site names


def speakable(text: str) -> str:
    """Text for the speaker: no links, no markdown, no citation marks. [audio tags] are left alone."""
    text = _CITATION.sub("", text)
    text = _MD_LINK.sub(_link_label, text)
    text = _LINK_TAIL.sub("", text)
    text = _URL.sub("", text)
    text = _CITE_MARK.sub("", text)
    text = text.replace("*", "").replace("`", "")
    text = re.sub(r"\(\s*\)", "", text)                         # empty brackets left behind
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    return text.strip()


def clean_url(url: str) -> str:
    """Drop tracking parameters (?utm_source=openai ...) so the link I see is short and clean."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def citations(output_items) -> list[dict]:
    """The sources the model cited, from the structured annotations: [{"title": ..., "url": ...}], no repeats."""
    found: dict[str, str] = {}
    for item in output_items:
        if getattr(item, "type", "") != "message":
            continue
        for part in getattr(item, "content", None) or []:
            for ann in getattr(part, "annotations", None) or []:
                if getattr(ann, "type", "") != "url_citation":
                    continue
                url = clean_url(getattr(ann, "url", "") or "")
                if url:
                    found.setdefault(url, getattr(ann, "title", "") or url)
    return [{"title": title, "url": url} for url, title in found.items()]


if __name__ == "__main__":
    from types import SimpleNamespace as NS

    # Real replies from search_check.py: the citation arrives as its own "sentence" and must vanish.
    assert speakable("([apnews.com](https://apnews.com/article/15c69f?utm_source=openai))") == ""
    assert speakable("([rockstargames.com](https://www.rockstargames.com/fr/newswire/x?utm_source=openai))") == ""
    assert speakable("Take-Two says it made a record $3.79 billion in first-day retail sales.") == \
        "Take-Two says it made a record $3.79 billion in first-day retail sales."
    # A link with real words keeps the words; a link that is only a site name disappears.
    assert speakable("It was reported by [the Associated Press](https://apnews.com/x).") == \
        "It was reported by the Associated Press."
    assert speakable("Sales were huge ([axios.com](https://axios.com/y)).") == "Sales were huge."
    # Bare addresses, markdown leftovers, citation marks.
    assert speakable("See https://example.com/page for more.") == "See for more."
    assert speakable("Done.\u3010source\u3011") == "Done."
    assert speakable("**Big** news.") == "Big news."
    assert speakable("Something](https://x.com/a) happened.") == "Something happened."
    # Audio tags must survive.
    assert speakable("[thoughtful] Hmm, that works.") == "[thoughtful] Hmm, that works."

    assert clean_url("https://a.com/x?utm_source=openai&id=5") == "https://a.com/x?id=5"
    assert clean_url("https://a.com/x?utm_source=openai") == "https://a.com/x"

    reply = NS(type="message", content=[NS(annotations=[
        NS(type="url_citation", url="https://apnews.com/a?utm_source=openai", title="Record sales"),
        NS(type="url_citation", url="https://apnews.com/a", title="Record sales again"),   # same page: one entry
        NS(type="url_citation", url="https://axios.com/b?utm_source=openai", title="Axios"),
    ])])
    search_call = NS(type="web_search_call")
    found = citations([search_call, reply])
    assert found == [{"title": "Record sales", "url": "https://apnews.com/a"},
                     {"title": "Axios", "url": "https://axios.com/b"}], found

    print("speech_clean: all checks passed.")
