"""web_search: OpenAI's HOSTED search tool.

Unlike open_app, nothing runs in our code: OpenAI runs the search on its side, inside the same request, and
the model answers from what it found (verified with search_check.py). So there is no run() here, and the tool
registry never sees a call for it. The model decides when to search; the hands paragraph in the prompt tells it
to search only when I ask it to look something up, or when the answer clearly depends on current information.

Cost: about 1 cent per search call plus the search text at Luna's token rates. The tool definition adds about
4.4k input tokens to EVERY request, even plain chat (a fraction of a cent).
"""

PERMISSION = "read"                       # it only reads the web
ABILITY = "search the web when I ask you to look something up"

# "low" context = faster and cheaper, plenty for a spoken answer.
# user_location is only a hint to bias the results (country only, no city); delete that line to send nothing.
SCHEMA = {
    "type": "web_search",
    "search_context_size": "low",
    "user_location": {"type": "approximate", "country": "IN"},
}
