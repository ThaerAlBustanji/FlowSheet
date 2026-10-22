import datetime
import io
import json
import shutil
import tempfile
from unittest import mock

from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from core.grok import GrokError

from .ai_mapping import (
    AISuggestionError,
    build_prompt_input,
    clean_suggestions,
    suggestions_to_json,
)
from .models import ImportJob
from .services import SheetData, read_sheet

TEMP_MEDIA_ROOT = tempfile.mkdtemp()
FAKE_KEY = "gsk_test-key-not-real"
HEADERS = ["Ref", None, "Title", "Placed", "Notes"]
ROWS = [
    ["R-1", "x", "First", datetime.date(2026, 1, 1), "alpha"],
    ["R-2", None, "Second", datetime.date(2026, 1, 2), "beta"],
    ["R-3", "y", "Third", datetime.date(2026, 1, 3), "gamma"],
    ["R-4", None, "Fourth", datetime.date(2026, 1, 4), "delta"],
    ["R-5", None, "SECRET-ROW-5", datetime.date(2026, 1, 5), "epsilon"],
]


def workbook_bytes(headers=HEADERS, rows=ROWS):
    workbook = Workbook()
    for row in [headers, *rows]:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def entry(field, column, header, confidence="high", reason="Looks right."):
    return {"field": field, "column": column, "header": header, "confidence": confidence, "reason": reason}


GOOD_REPLY = {"suggestions": [
    entry("record_id", 0, "Ref", reason="Unique reference codes."),
    entry("name_or_title", 2, "Title", "medium", "Short names."),
    entry("date", 3, "Placed"),
    entry("category", None, None, "low", "No column holds categories."),
    entry("description", 4, "Notes", "low", "Free text."),
]}


class CleanSuggestionsTests(SimpleTestCase):
    def test_valid_and_null_suggestions(self):
        result = clean_suggestions(GOOD_REPLY, HEADERS)

        self.assertEqual(
            [(s.field, s.column, s.confidence, s.note) for s in result],
            [
                ("record_id", 0, "high", ""),
                ("name_or_title", 2, "medium", ""),
                ("date", 3, "high", ""),
                ("category", None, "low", ""),
                ("description", 4, "low", ""),
            ],
        )

    def test_missing_fields_become_no_suggestion(self):
        result = clean_suggestions({"suggestions": [entry("date", 3, "Placed")]}, HEADERS)

        self.assertEqual([s.column for s in result], [None, None, 3, None, None])

    def test_blank_header_is_matched_as_null(self):
        result = clean_suggestions({"suggestions": [entry("category", 1, None)]}, HEADERS)

        self.assertEqual(result[3].column, 1)

    def test_malformed_replies_are_rejected(self):
        bad = {
            "not an object": [],
            "no list": {"suggestions": "record_id=0"},
            "entry not object": {"suggestions": ["record_id"]},
            "extra key": {"suggestions": [{**entry("date", 3, "Placed"), "extra": 1}]},
            "missing key": {"suggestions": [{"field": "date", "column": 3}]},
            "unknown field": {"suggestions": [entry("amount", 0, "Ref")]},
            "repeated field": {"suggestions": [entry("date", 3, "Placed"), entry("date", 3, "Placed")]},
            "string column": {"suggestions": [entry("date", "3", "Placed")]},
            "bool column": {"suggestions": [entry("date", True, "Ref")]},
            "float column": {"suggestions": [entry("date", 3.0, "Placed")]},
            "bad confidence": {"suggestions": [entry("date", 3, "Placed", "certain")]},
            "numeric header": {"suggestions": [entry("date", 3, 5)]},
            "reason not text": {"suggestions": [entry("date", 3, "Placed", reason=None)]},
        }
        for name, reply in bad.items():
            with self.subTest(name), self.assertLogs("imports.ai_mapping", "WARNING"):
                with self.assertRaises(AISuggestionError) as ctx:
                    clean_suggestions(reply, HEADERS)
                self.assertEqual(ctx.exception.code, "ai_malformed_response")

    def test_invalid_index_and_header_mismatch_are_discarded(self):
        result = clean_suggestions({"suggestions": [
            entry("record_id", 9, "Ref"),
            entry("name_or_title", -1, "Ref"),
            entry("date", 3, "Ordered"),  # wrong header for column 3
        ]}, HEADERS)

        self.assertEqual([s.column for s in result[:3]], [None, None, None])
        self.assertIn("doesn't exist", result[0].note)
        self.assertIn("doesn't exist", result[1].note)
        self.assertIn("header didn't match", result[2].note)

    def test_duplicate_column_keeps_most_confident_then_template_order(self):
        result = clean_suggestions({"suggestions": [
            entry("record_id", 2, "Title", "low"),
            entry("name_or_title", 2, "Title", "high"),
            entry("category", 4, "Notes", "medium"),
            entry("description", 4, "Notes", "medium"),
        ]}, HEADERS)

        self.assertEqual([s.column for s in result], [None, 2, None, 4, None])
        self.assertIn("suggested for Name or Title", result[0].note)
        self.assertIn("suggested for Category", result[4].note)

    def test_reasons_are_normalised_and_bounded(self):
        result = clean_suggestions({"suggestions": [entry("date", 3, "Placed", reason="a \n\n b" + "x" * 500)]}, HEADERS)

        self.assertTrue(result[2].reason.startswith("a b"))
        self.assertLessEqual(len(result[2].reason), 200)

    def test_serialized_suggestions_round_trip_through_cleaning(self):
        cleaned = clean_suggestions(GOOD_REPLY, HEADERS)

        again = clean_suggestions(json.loads(suggestions_to_json(cleaned, HEADERS)), HEADERS)

        self.assertEqual([s.column for s in again], [s.column for s in cleaned])


class PromptInputTests(SimpleTestCase):
    def test_sends_only_fields_headers_and_a_few_examples(self):
        sheet = read_sheet(io.BytesIO(workbook_bytes()))

        payload = json.loads(build_prompt_input(sheet))

        self.assertEqual(set(payload), {"template_fields", "columns"})
        self.assertEqual([f["key"] for f in payload["template_fields"]],
                         ["record_id", "name_or_title", "date", "category", "description"])
        self.assertEqual([c["header"] for c in payload["columns"]], ["Ref", None, "Title", "Placed", "Notes"])
        self.assertTrue(all(len(c["examples"]) <= 3 for c in payload["columns"]))
        self.assertNotIn("SECRET-ROW-5", json.dumps(payload))  # rows beyond the sample are never sent

    def test_long_values_are_truncated(self):
        sheet = SheetData("S", ["H" * 300], [(2, ["v" * 300])])

        column = json.loads(build_prompt_input(sheet))["columns"][0]

        self.assertEqual(len(column["header"]), 100)
        self.assertEqual(len(column["examples"][0]), 60)

    def test_wide_sheets_drop_examples_then_give_up(self):
        def sheet(width):
            return SheetData("S", [f"Header {i}" for i in range(width)], [(2, ["v" * 60] * width)])

        medium = json.loads(build_prompt_input(sheet(100)))
        self.assertTrue(all(len(c["examples"]) <= 1 for c in medium["columns"]))
        with self.assertRaises(AISuggestionError):
            build_prompt_input(sheet(1000))


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT, GROQ_API_KEY=FAKE_KEY)
class MappingAISuggestionViewTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.job = ImportJob(original_filename="data.xlsx")
        self.job.file.save("ignored.xlsx", ContentFile(workbook_bytes()), save=True)
        self.url = reverse("imports:mapping", args=[self.job.id])

    def post(self, action, fields=None, **extra):
        data = {"action": action, "source_headers": json.dumps(HEADERS), **extra}
        for key, value in (fields or {}).items():
            data[f"field_{key}"] = value
        return self.client.post(self.url, data)

    def test_ai_is_never_called_on_page_load_or_save(self):
        with mock.patch("core.grok.create_response") as create:
            page = self.client.get(self.url)
            self.post("save", {"record_id": "0"})

        create.assert_not_called()
        self.assertContains(page, '<button class="button button-brand" type="submit" name="action" value="suggest" aria-describedby="ai-note"')
        self.assertContains(page, '<span class="button-label">Suggest Mappings with AI</span>')
        self.assertContains(page, "AI-Powered Mapping")
        # Apply is only offered once there are suggestions to apply.
        self.assertNotContains(page, 'value="apply"')

    def test_suggestions_are_shown_but_not_saved(self):
        with mock.patch("core.grok.create_response", return_value=GOOD_REPLY) as create:
            response = self.post("suggest", {"category": "1"})

        self.assertEqual(response.status_code, 200)
        create.assert_called_once()
        self.assertIn("json_schema", create.call_args.kwargs)
        self.assertContains(response, "AI suggestions are ready. Nothing has been changed or saved")
        self.assertContains(
            response, '<button class="button button-outline-light" type="submit" name="action" value="apply">Apply Suggestions</button>'
        )
        self.assertContains(response, '<span class="ai-choice">A · Ref</span>')
        self.assertContains(response, '<span class="badge badge-confidence-medium">Medium</span>')
        self.assertContains(response, "Unique reference codes.")
        self.assertContains(response, "Nothing saved yet")
        # The user's current (unsaved) selection is kept, and nothing is applied or stored.
        self.assertContains(response, '<option value="1" selected>B · Column 2</option>')
        self.assertNotContains(response, '<option value="0" selected>')
        self.job.refresh_from_db()
        self.assertIsNone(self.job.column_mapping)

    def test_only_bounded_data_is_sent(self):
        with mock.patch("core.grok.create_response", return_value=GOOD_REPLY) as create:
            self.post("suggest")

        instructions, prompt_input = create.call_args.args
        self.assertNotIn(FAKE_KEY, instructions + prompt_input)
        self.assertNotIn("SECRET-ROW-5", prompt_input)
        self.assertNotIn("epsilon", prompt_input)

    def test_ai_failure_keeps_selections_and_hides_details(self):
        failure = GrokError("The AI service is not available right now.", code="ai_unavailable")
        with mock.patch("core.grok.create_response", side_effect=failure):
            response = self.post("suggest", {"record_id": "0", "date": "3"})

        self.assertEqual(response.status_code, 502)
        self.assertContains(response, "The AI service is not available right now.", status_code=502)
        self.assertContains(response, "Your current selections are unchanged.", status_code=502)
        self.assertContains(response, '<option value="0" selected>A · Ref</option>', status_code=502)
        self.assertContains(response, '<option value="3" selected>D · Placed</option>', status_code=502)
        self.assertNotContains(response, FAKE_KEY, status_code=502)

    def test_malformed_ai_reply_is_rejected(self):
        with mock.patch("core.grok.create_response", return_value={"suggestions": [{"field": "date"}]}), \
                self.assertLogs("imports.ai_mapping", "WARNING"):
            response = self.post("suggest")

        self.assertEqual(response.status_code, 502)
        self.assertContains(response, "couldn&#x27;t use", status_code=502)
        self.assertNotContains(response, 'name="ai_suggestions"', status_code=502)

    def test_invalid_and_duplicate_suggestions_are_discarded_on_the_page(self):
        reply = {"suggestions": [
            entry("record_id", 42, "Ref"),
            entry("name_or_title", 2, "Title", "high"),
            entry("category", 2, "Title", "low"),
        ]}
        with mock.patch("core.grok.create_response", return_value=reply):
            response = self.post("suggest")

        self.assertContains(response, "Discarded: the AI referred to a column that doesn&#x27;t exist.")
        self.assertContains(response, "Discarded: the same column was suggested for Name or Title.")

    @override_settings(GROQ_API_KEY="")
    def test_not_configured_disables_button_and_never_calls_network(self):
        page = self.client.get(self.url)
        with mock.patch("core.grok._opener.open") as network, self.assertLogs("core.grok", "WARNING"):
            response = self.post("suggest", {"record_id": "0"})

        self.assertContains(page, 'value="suggest" disabled')
        self.assertContains(page, "AI suggestions are not configured on this server.")
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "AI analysis is not configured on this server.", status_code=503)
        self.assertContains(response, '<option value="0" selected>A · Ref</option>', status_code=503)
        network.assert_not_called()

    def test_reasons_from_the_ai_are_escaped(self):
        reply = {"suggestions": [entry("date", 3, "Placed", reason="<script>alert(1)</script>")]}
        with mock.patch("core.grok.create_response", return_value=reply):
            response = self.post("suggest")

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")

    # ---- Applying ----

    def suggestions_json(self, reply=GOOD_REPLY):
        return suggestions_to_json(clean_suggestions(reply, HEADERS), HEADERS)

    def test_apply_fills_the_form_without_saving(self):
        response = self.post("apply", {"category": "1"}, ai_suggestions=self.suggestions_json())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Applied 4 suggestions to the form. They are not saved until you click Save mapping.")
        for option in ('<option value="0" selected>A · Ref</option>',
                       '<option value="2" selected>C · Title</option>',
                       '<option value="3" selected>D · Placed</option>',
                       '<option value="4" selected>E · Notes</option>',
                       '<option value="1" selected>B · Column 2</option>'):  # kept: no suggestion for category
            self.assertContains(response, option)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.column_mapping)

        # The user then saves through the normal action.
        self.post("save", {"record_id": "0", "name_or_title": "2", "date": "3", "category": "1", "description": "4"})
        self.job.refresh_from_db()
        self.assertEqual(self.job.column_mapping["fields"]["date"], {"column": 3, "header": "Placed"})

    def test_apply_clears_a_conflicting_current_selection(self):
        reply = {"suggestions": [entry("name_or_title", 2, "Title")]}

        response = self.post("apply", {"category": "2"}, ai_suggestions=self.suggestions_json(reply))

        html = response.content.decode()
        self.assertEqual(html.count('<option value="2" selected>'), 1)
        start = html.index('name="field_category"')
        self.assertNotIn(" selected>", html[start:html.index("</select>", start)])

    def test_tampered_apply_payload_is_checked_again(self):
        tampered = json.dumps({"suggestions": [entry("record_id", 99, "Ref"), entry("date", 0, "Placed")]})

        response = self.post("apply", ai_suggestions=tampered)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Applied 0 suggestions")
        self.assertNotContains(response, " selected>")

    def test_malformed_apply_payload_keeps_selections(self):
        with self.assertLogs("imports.ai_mapping", "WARNING"):
            response = self.post("apply", {"record_id": "0"}, ai_suggestions="not json")

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, '<option value="0" selected>A · Ref</option>', status_code=400)
        self.job.refresh_from_db()
        self.assertIsNone(self.job.column_mapping)

    def test_unknown_action_is_rejected(self):
        self.assertEqual(self.post("delete").status_code, 400)
