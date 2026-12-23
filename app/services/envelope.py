"""Shared envelope parsing helpers.

Both the live travel turn (``travel_agent``) and the history replay
(``session_store``) need to read the model's JSON envelope out of a free-form
completion and to normalise the advisory ``warnings`` field. Keeping the two
on one implementation stops history replays from drifting away from the live
API response.
"""

from __future__ import annotations

import json
from typing import Any

# Prefix of the internal correction prompt. Session history uses it to tell
# retry turns apart from real user turns.
CORRECTION_PROMPT_PREFIX = "The previous final response was not valid for this API."


class EnvelopeParseError(ValueError):
    """The completion did not contain a decodable JSON object."""


def normalize_warnings(raw: Any) -> list[str]:
    """Coerce the advisory ``warnings`` field into a list of strings.

    Models occasionally emit a single string, ``null``, a number or an object.
    None of these should discard an otherwise complete itinerary.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    elif not isinstance(raw, list):
        return []
    return [item.strip() for item in raw if isinstance(item, str) and item.strip()]


def extract_json_object(text: Any) -> dict[str, Any]:
    """Return the first complete JSON object found in ``text``.

    Scans for a balanced ``{ ... }`` block while respecting JSON strings and
    escapes, so surrounding prose (even prose containing braces) or a
    ```json fence does not break extraction. Tries each opening brace in turn
    and returns the first candidate that decodes to a JSON object.
    """
    if not isinstance(text, str) or not text:
        raise EnvelopeParseError("No JSON object was found")

    last_error = EnvelopeParseError("No JSON object was found")
    index = 0
    while True:
        start = text.find("{", index)
        if start < 0:
            break
        index = start + 1
        depth = 0
        in_string = False
        escaped = False
        end = -1
        for position in range(start, len(text)):
            char = text[position]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = position
                    break
        if end < 0:
            last_error = EnvelopeParseError("JSON object was not closed")
            continue
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            last_error = EnvelopeParseError(f"Invalid JSON: {exc.msg}")
            continue
        if not isinstance(payload, dict):
            last_error = EnvelopeParseError("Response is not a JSON object")
            continue
        return payload
    raise last_error
