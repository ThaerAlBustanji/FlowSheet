"""Minimal server-side client for the AI provider used by FlowSheet.

The provider is Groq's OpenAI-compatible Chat Completions API
(https://api.groq.com/openai/v1). The module keeps its original name so callers
are unchanged.

Uses only the standard library. Every failure is raised as GrokError, whose
message is safe to show to users; diagnostic details go to the server log only.
"""

import json
import logging
import re
import socket
import urllib.error
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)

# Guards against accidentally sending large amounts of workbook data.
MAX_INPUT_CHARS = 20_000

# The value shipped in .env.example; treat it as "not configured".
PLACEHOLDER_API_KEY = "your-groq-api-key-here"

USER_AGENT = "FlowSheet/1.0"
MAX_LOGGED_ERROR_CHARS = 200


class GrokError(Exception):
    """An AI request failed. The message is safe to show to users."""

    def __init__(self, message, code):
        super().__init__(message)
        self.message = message
        self.code = code


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    # urllib would resend the Authorization header to the redirect target.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirectHandler)


def _api_key():
    key = (settings.GROQ_API_KEY or "").strip()
    return "" if key == PLACEHOLDER_API_KEY else key


def is_configured():
    return bool(_api_key()) and settings.GROQ_API_BASE_URL.startswith("https://")


def create_response(instructions, input_text, *, json_schema=None, schema_name="result",
                    max_output_tokens=1024):
    """Send one prompt to the AI provider and return its reply.

    Returns the reply text, or the parsed object when `json_schema` is given
    (requested with strict structured outputs).
    """
    if not is_configured():
        logger.warning("AI request skipped: GROQ_API_KEY or GROQ_API_BASE_URL not configured")
        raise GrokError("AI analysis is not configured on this server.", code="ai_not_configured")

    if len(instructions) + len(input_text) > MAX_INPUT_CHARS:
        raise GrokError("There is too much data to send for AI analysis.", code="ai_input_too_large")

    payload = {
        "model": settings.GROQ_MODEL,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": input_text},
        ],
        "max_completion_tokens": max_output_tokens,
        "temperature": 0,
    }
    if json_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "schema": json_schema,
                "strict": True,
            },
        }

    data = _post("/chat/completions", payload)
    text = _output_text(data)
    if json_schema is None:
        return text
    try:
        return json.loads(text)
    except ValueError:
        logger.error("AI provider returned invalid JSON for schema %r", schema_name)
        raise _bad_response()


def _post(path, payload):
    request = urllib.request.Request(
        settings.GROQ_API_BASE_URL.rstrip("/") + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {_api_key()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with _opener.open(request, timeout=settings.GROQ_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        _log_http_error(exc)
        if exc.code in (401, 403):
            raise GrokError("The AI service is not available right now.", code="ai_auth_failed")
        if exc.code == 429:
            raise GrokError(
                "The AI service is busy. Please try again in a moment.", code="ai_rate_limited"
            )
        raise _unavailable()
    except (TimeoutError, socket.timeout):
        logger.warning("AI request timed out after %ss", settings.GROQ_TIMEOUT_SECONDS)
        raise GrokError("The AI service took too long to respond.", code="ai_timeout")
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            logger.warning("AI request timed out after %ss", settings.GROQ_TIMEOUT_SECONDS)
            raise GrokError("The AI service took too long to respond.", code="ai_timeout")
        logger.error("AI request failed: %s", exc.reason)
        raise _unavailable()
    except (OSError, ValueError):
        logger.exception("AI request failed")
        raise _unavailable()


def _output_text(data):
    choices = data.get("choices") if isinstance(data, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        logger.error(
            "AI response not completed: finish_reason=%r",
            choice.get("finish_reason") if isinstance(choice, dict) else None,
        )
        raise _bad_response()

    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    text = content.strip() if isinstance(content, str) else ""
    if not text:
        logger.error("AI response contained no output text")
        raise _bad_response()
    return text


def _log_http_error(exc):
    # Log the status and the provider's error type/code/message only. The raw body is not
    # logged because it can echo generated output (and so workbook data); headers never are.
    logger.error("AI provider returned HTTP %s: %s", exc.code, _error_summary(exc))


_SECRET_LIKE = re.compile(r"(?i)\bbearer\s+\S+|\b(?:gsk|xai|sk)[-_][A-Za-z0-9_\-]{6,}")


def _clean(value, limit):
    """A short, single-line, secret-redacted rendering of one provider error field."""
    if value is None:
        return "-"
    text = _SECRET_LIKE.sub("[redacted]", " ".join(str(value).split()))
    return repr(text[:limit] + ("…" if len(text) > limit else ""))


def _error_summary(exc):
    try:
        raw = exc.read(4096) or b""
    except Exception:
        return "(error body unavailable)"
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return f"(non-JSON error body, {len(raw)} bytes)"

    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        type_, code, message = error.get("type"), error.get("code"), error.get("message")
    elif isinstance(error, str):
        type_, code, message = None, None, error
    elif isinstance(data, dict) and isinstance(data.get("message"), str):
        type_, code, message = data.get("type"), data.get("code"), data["message"]
    else:
        # Unknown shape: report only the top-level field names, never their values.
        keys = sorted(str(key) for key in data)[:10] if isinstance(data, dict) else type(data).__name__
        return f"(unrecognized error shape; top-level keys: {keys})"
    return (
        f"type={_clean(type_, 60)} code={_clean(code, 60)} "
        f"message={_clean(message, MAX_LOGGED_ERROR_CHARS)}"
    )


def _unavailable():
    return GrokError("The AI service is not available right now.", code="ai_unavailable")


def _bad_response():
    return GrokError("The AI service returned an unexpected response.", code="ai_bad_response")
