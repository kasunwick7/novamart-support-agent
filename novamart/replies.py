"""Read a Responses API result and build the reply the customer sees.

Pure functions with no network calls, so unit tests can feed them fake responses.

A response's `output` is a list of items. The ones used here:
- "file_search_call": the agent searched the policy documents; `queries` holds what it searched for.
- "function_call": the model asks our code to run a tool (see novamart/tools.py).
- "message": the reply; each "output_text" part has `text` and `annotations`, and a
  "file_citation" annotation names a policy file the answer drew on.
"""

import re
from typing import Any

# The exact sentence the system prompt requires when the documents don't answer a
# question. Keep it in step with prompts/system_prompt.md.
NOT_COVERED_SENTENCE = "NovaMart's policy documents don't cover this."

# A source line the model wrote itself, such as "Source: x.pdf", "**Sources used:** x.pdf"
# or "References:", plus any bullet lines directly under it ("- x.pdf", "1. x.pdf").
_MODEL_SOURCE_LINE = re.compile(
    r"^[ \t]*[*_]*(?:sources?|references?|citations?)(?:[ \t]+used)?[*_]*[ \t]*:.*$"
    r"(?:\n[ \t]*(?:[-*•]|\d+\.)[ \t].*$)*\n?",
    re.IGNORECASE | re.MULTILINE,
)

# A citation marker the model typed into its text instead of leaving it to Foundry,
# e.g. U+E200 "filecite" U+E202 "turn0file0" U+E202 (seen once in 72 evaluation runs).
# The markers are Unicode private-use characters; a label ("cite", "turn0file1") counts as
# part of the marker only when another marker character follows it, so a word glued to
# the end of a marker stays. The Source line comes from annotations.
_RAW_CITATION_MARKER = re.compile(r"[\ue000-\uf8ff](?:\w*[\ue000-\uf8ff])*")

# Spaces or tabs left where a citation marker was removed: before punctuation,
# or doubled inside a line ("Policy  and"). Indentation at a line start is kept.
_SPACE_BEFORE_PUNCTUATION = re.compile(r"[ \t]+([.,;:!?])")
_DOUBLE_SPACE = re.compile(r"(?<=\S)[ \t]{2,}(?=\S)")
_TRAILING_SPACE = re.compile(r"[ \t]+$", re.MULTILINE)


def _items(response: Any, item_type: str) -> list[Any]:
    return [item for item in (getattr(response, "output", None) or []) if getattr(item, "type", None) == item_type]


def _text_parts(response: Any) -> list[Any]:
    return [
        part
        for message in _items(response, "message")
        for part in (getattr(message, "content", None) or [])
        if getattr(part, "type", None) == "output_text"
    ]


def function_calls(response: Any) -> list[Any]:
    """The tool calls the model asked for: items with `name`, `arguments` (JSON text) and `call_id`."""
    return _items(response, "function_call")


def file_search_queries(response: Any) -> list[list[str]]:
    """The queries of each file search call in the response, in order."""
    return [list(getattr(call, "queries", None) or []) for call in _items(response, "file_search_call")]


def failed_file_searches(response: Any) -> int:
    """How many file search calls in the response failed (status "failed").

    A failed search means the answer could not be checked against the policy
    documents, so chat.run_turn does not show it.
    """
    return sum(1 for call in _items(response, "file_search_call") if getattr(call, "status", None) == "failed")


def retrieved_files(response: Any) -> list[str]:
    """File names file search actually returned, without duplicates.

    Foundry fills a file_search_call's `results` only when the request asks for them
    with include=["file_search_call.results"] (chat._ask_agent does).
    """
    files: list[str] = []
    for call in _items(response, "file_search_call"):
        for result in getattr(call, "results", None) or []:
            name = getattr(result, "filename", None)
            if name and name not in files:
                files.append(name)
    return files


def cited_files(response: Any) -> list[str]:
    """File names cited in the reply, in first-cited order, without duplicates."""
    files: list[str] = []
    for part in _text_parts(response):
        for annotation in getattr(part, "annotations", None) or []:
            name = getattr(annotation, "filename", None)
            if getattr(annotation, "type", None) == "file_citation" and name and name not in files:
                files.append(name)
    return files


def reply_text(response: Any) -> str:
    """The model's reply text: parts of one message joined directly, separate messages by a blank line."""
    messages = [
        "".join(
            getattr(part, "text", "")
            for part in (getattr(message, "content", None) or [])
            if getattr(part, "type", None) == "output_text"
        ).strip()
        for message in _items(response, "message")
    ]
    return "\n\n".join(text for text in messages if text)


def says_not_covered(text: str) -> bool:
    """True when the reply uses the fixed "not covered" sentence the system prompt requires."""
    # Curly apostrophes count as straight ones; the closing full stop is optional.
    return NOT_COVERED_SENTENCE.rstrip(".").lower() in text.replace("’", "'").lower()


def with_source(text: str, files: list[str]) -> str:
    """Drop any source line the model wrote and append one built from the cited files.

    A "not covered" reply gets no source line, even if the response carried citations
    for the documents the agent searched: none of them is a source for that answer.
    """
    cleaned = _MODEL_SOURCE_LINE.sub("", text)
    cleaned = _RAW_CITATION_MARKER.sub("", cleaned)
    # Foundry strips its inline citation markers but leaves the space before them: "drones) ."
    cleaned = _SPACE_BEFORE_PUNCTUATION.sub(r"\1", cleaned)
    cleaned = _DOUBLE_SPACE.sub(" ", cleaned)
    cleaned = _TRAILING_SPACE.sub("", cleaned).strip()
    if not files or says_not_covered(cleaned):
        return cleaned
    return f"{cleaned}\n\nSource: {', '.join(files)}"
