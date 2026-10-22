import io
import json
import socket
import urllib.error
from unittest import mock

from django.test import SimpleTestCase, override_settings

from core import grok

FAKE_KEY = "gsk_test-key-not-real"

configured = override_settings(
    GROQ_API_KEY=FAKE_KEY,
    GROQ_API_BASE_URL="https://api.groq.com/openai/v1",
    GROQ_MODEL="test-model",
    GROQ_TIMEOUT_SECONDS=5,
)


def completed_response(text, finish_reason="stop"):
    body = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": finish_reason,
            }
        ],
    }
    response = mock.MagicMock()
    response.read.return_value = json.dumps(body).encode()
    response.__enter__.return_value = response
    return response


def http_error(status, body=b'{"error": {"message": "provider detail", "type": "invalid_request_error"}}'):
    return urllib.error.HTTPError(
        "https://api.groq.com/openai/v1/chat/completions", status, "error", {}, io.BytesIO(body)
    )


class GrokConfigurationTests(SimpleTestCase):
    @override_settings(GROQ_API_KEY="")
    def test_missing_key_raises_without_network_call(self):
        with mock.patch.object(grok._opener, "open") as open_mock, \
                self.assertLogs("core.grok", "WARNING"):
            with self.assertRaises(grok.GrokError) as ctx:
                grok.create_response("Be brief.", "Hello")

        self.assertEqual(ctx.exception.code, "ai_not_configured")
        open_mock.assert_not_called()

    @override_settings(GROQ_API_KEY=grok.PLACEHOLDER_API_KEY)
    def test_placeholder_key_counts_as_not_configured(self):
        self.assertFalse(grok.is_configured())

    @override_settings(GROQ_API_KEY=FAKE_KEY, GROQ_API_BASE_URL="http://api.groq.com/openai/v1")
    def test_non_https_base_url_counts_as_not_configured(self):
        self.assertFalse(grok.is_configured())


@configured
class GrokRequestTests(SimpleTestCase):
    def test_sends_authorized_chat_completion_and_returns_text(self):
        with mock.patch.object(grok._opener, "open", return_value=completed_response("Hi")) as open_mock:
            result = grok.create_response("Be brief.", "Hello")

        self.assertEqual(result, "Hi")
        request = open_mock.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {FAKE_KEY}")
        self.assertEqual(request.get_header("User-agent"), grok.USER_AGENT)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"], [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hello"},
        ])
        self.assertEqual(payload["max_completion_tokens"], 1024)
        self.assertNotIn("response_format", payload)
        self.assertEqual(open_mock.call_args.kwargs["timeout"], 5)

    def test_json_schema_reply_is_parsed_with_strict_structured_output(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        with mock.patch.object(grok._opener, "open", return_value=completed_response('{"ok": true}')) as open_mock:
            result = grok.create_response("Reply in JSON.", "Hello", json_schema=schema, schema_name="check")

        self.assertEqual(result, {"ok": True})
        payload = json.loads(open_mock.call_args.args[0].data)
        self.assertEqual(payload["response_format"], {
            "type": "json_schema",
            "json_schema": {"name": "check", "schema": schema, "strict": True},
        })

    def test_oversized_input_is_rejected_before_sending(self):
        with mock.patch.object(grok._opener, "open") as open_mock:
            with self.assertRaises(grok.GrokError) as ctx:
                grok.create_response("x", "y" * grok.MAX_INPUT_CHARS)

        self.assertEqual(ctx.exception.code, "ai_input_too_large")
        open_mock.assert_not_called()

    def assert_safe_error(self, side_effect, expected_code, log_level="ERROR"):
        with mock.patch.object(grok._opener, "open", side_effect=side_effect), \
                self.assertLogs("core.grok", log_level) as logs:
            with self.assertRaises(grok.GrokError) as ctx:
                grok.create_response("Be brief.", "Hello")

        self.assertEqual(ctx.exception.code, expected_code)
        self.assertNotIn(FAKE_KEY, ctx.exception.message)
        self.assertNotIn("provider detail", ctx.exception.message)
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))
        return logs

    def test_auth_failure_is_mapped_to_safe_error(self):
        self.assert_safe_error(http_error(401), "ai_auth_failed")

    def test_rate_limit_is_mapped_to_safe_error(self):
        self.assert_safe_error(http_error(429), "ai_rate_limited")

    def test_server_error_is_mapped_to_safe_error(self):
        self.assert_safe_error(http_error(500), "ai_unavailable")

    def test_redirect_is_not_followed(self):
        # The no-redirect handler surfaces 3xx responses as HTTPError.
        self.assert_safe_error(http_error(302), "ai_unavailable")

    def test_timeout_is_mapped_to_safe_error(self):
        self.assert_safe_error(socket.timeout("timed out"), "ai_timeout", "WARNING")

    def test_connection_failure_is_mapped_to_safe_error(self):
        self.assert_safe_error(urllib.error.URLError("refused"), "ai_unavailable")

    def test_error_log_has_type_and_message_but_not_generated_output(self):
        body = json.dumps({"error": {
            "message": "Generated JSON does not match the expected schema.",
            "type": "invalid_request_error",
            "code": "json_validate_failed",
            "failed_generation": '{"header": "Customer SSN 123-45-6789"}',
        }}).encode()

        logs = self.assert_safe_error(http_error(400, body), "ai_unavailable")

        output = "\n".join(logs.output)
        self.assertIn("HTTP 400", output)
        self.assertIn("json_validate_failed", output)
        self.assertNotIn("123-45-6789", output)

    def test_non_json_error_body_is_not_logged(self):
        logs = self.assert_safe_error(http_error(403, b"<html>blocked: secret-ish page</html>"), "ai_auth_failed")

        output = "\n".join(logs.output)
        self.assertNotIn("secret-ish", output)
        self.assertIn("non-JSON error body", output)

    def test_string_error_message_is_logged(self):
        # Previously this shape produced "HTTP 400:" with nothing after it.
        body = json.dumps({"error": "property 'column' has an unsupported type"}).encode()

        logs = self.assert_safe_error(http_error(400, body), "ai_unavailable")

        self.assertIn("message=\"property 'column' has an unsupported type\"", "\n".join(logs.output))

    def test_logged_message_is_single_line_limited_and_redacted(self):
        message = "Invalid key gsk_abcdefghijkl1234 and Bearer gsk_zzzzzzzz \n\n" + "x" * 500
        body = json.dumps({"error": {"message": message, "type": "invalid_request_error"}}).encode()

        logs = self.assert_safe_error(http_error(400, body), "ai_unavailable")

        output = "\n".join(logs.output)
        self.assertNotIn("gsk_abcdefghijkl1234", output)
        self.assertNotIn("gsk_zzzzzzzz", output)
        self.assertIn("[redacted]", output)
        self.assertNotIn("\n\n", output)
        self.assertLess(len(output), 400)

    def test_unknown_error_shape_logs_field_names_only(self):
        body = json.dumps({"detail": "Customer SSN 123-45-6789", "status": 400}).encode()

        logs = self.assert_safe_error(http_error(400, body), "ai_unavailable")

        output = "\n".join(logs.output)
        self.assertIn("top-level keys: ['detail', 'status']", output)
        self.assertNotIn("123-45-6789", output)

    def test_truncated_response_is_rejected(self):
        self.assert_safe_error([completed_response("partial", finish_reason="length")], "ai_bad_response")

    def test_response_without_choices_is_rejected(self):
        response = completed_response("x")
        response.read.return_value = json.dumps({"choices": []}).encode()
        self.assert_safe_error([response], "ai_bad_response")

    def test_empty_content_is_rejected(self):
        self.assert_safe_error([completed_response("   ")], "ai_bad_response")

    def test_invalid_json_reply_is_rejected(self):
        with mock.patch.object(grok._opener, "open", return_value=completed_response("not json")), \
                self.assertLogs("core.grok", "ERROR"):
            with self.assertRaises(grok.GrokError) as ctx:
                grok.create_response("x", "y", json_schema={"type": "object"})

        self.assertEqual(ctx.exception.code, "ai_bad_response")


class RedirectHandlerTests(SimpleTestCase):
    def test_redirect_handler_refuses_to_follow(self):
        handler = grok._NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/")
        )
