"""Stand-ins for the errors the OpenAI client raises, built without an HTTP call.

The error classes read only a few fields from the HTTP response, so a
SimpleNamespace with those fields is enough (the HTTP library itself is not
importable in this environment).
"""

from types import SimpleNamespace as NS

import openai

REQUEST = NS(headers={}, method="POST", url="https://example.test")

_BY_STATUS = {
    400: openai.BadRequestError,
    401: openai.AuthenticationError,
    403: openai.PermissionDeniedError,
    404: openai.NotFoundError,
    429: openai.RateLimitError,
}


def status_error(status: int, headers: dict | None = None, body: object = None) -> openai.APIStatusError:
    """The error the client raises for an HTTP status, e.g. status_error(429, {"retry-after": "2"})."""
    cls = _BY_STATUS.get(status, openai.InternalServerError if status >= 500 else openai.APIStatusError)
    response = NS(status_code=status, headers=headers or {}, request=REQUEST, history=[], next_request=None)
    return cls(f"HTTP {status}", response=response, body=body)


def connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(request=REQUEST)


def timeout_error() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=REQUEST)
