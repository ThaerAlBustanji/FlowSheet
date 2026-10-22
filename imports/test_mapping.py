import io
import json
import shutil
import tempfile
import uuid

from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .models import ImportJob
from .services import SheetData, column_samples
from .standard_template import STANDARD_TEMPLATE
from .transform import build_mapping_record, mapping_from_record, unmapped_columns

TEMP_MEDIA_ROOT = tempfile.mkdtemp()

HEADERS = ["Ref", None, "Title", "Placed", "Ref"]
ROWS = [
    ["R-1", "x", "First", None, "dup-1"],
    ["R-2", None, "Second", None, "dup-2"],
    ["R-3", "y", "Third", None, None],
    ["R-4", None, "Fourth", None, None],
]


def workbook_bytes(headers=HEADERS, rows=ROWS):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class MappingPageTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def create_job(self, content=None, **kwargs):
        job = ImportJob(original_filename="data.xlsx", **kwargs)
        job.file.save("ignored.xlsx", ContentFile(content or workbook_bytes()), save=True)
        return job

    def url(self, job):
        return reverse("imports:mapping", args=[job.id])

    def post(self, job, fields=None, headers=HEADERS, **extra):
        data = {"source_headers": json.dumps(headers), **extra}
        for key, value in (fields or {}).items():
            data[f"field_{key}"] = value
        return self.client.post(self.url(job), data)

    # ---- Rendering ----

    def test_page_lists_fields_in_order_with_not_mapped_option(self):
        job = self.create_job()

        response = self.client.get(self.url(job))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "imports/mapping.html")
        html = response.content.decode()
        positions = [html.index(f'name="field_{f.key}"') for f in STANDARD_TEMPLATE.fields]
        self.assertEqual(positions, sorted(positions))
        for field in STANDARD_TEMPLATE.fields:
            self.assertContains(response, f'<label class="field-label" for="map-{field.key}">{field.label}</label>')
        self.assertEqual(html.count('<option value="">Not mapped</option>'), 5)
        self.assertContains(response, 'name="csrfmiddlewaretoken"')

    def test_page_shows_source_columns_samples_and_blank_headers(self):
        job = self.create_job()

        response = self.client.get(self.url(job))

        self.assertContains(response, '<option value="1">B · Column 2</option>')
        self.assertContains(response, '<option value="4">E · Ref</option>')
        self.assertContains(response, '<span class="sample-chip" title="First">First</span>')
        self.assertContains(response, "No values")  # column D is blank in every row
        # Nothing is mapped yet, so every column is listed as an additional column.
        self.assertContains(response, "5 of 5 will be kept as additional columns")
        self.assertContains(response, 'value="[&quot;Ref&quot;, null, &quot;Title&quot;')

    def test_header_back_link_metadata_and_purpose(self):
        job = self.create_job()

        response = self.client.get(self.url(job))

        self.assertContains(response, '<div class="theme-brand">')
        self.assertContains(response, f'<a class="back-link" href="{reverse("imports:results", args=[job.id])}">')
        self.assertContains(response, "Back to workbook contents")
        self.assertContains(response, "Sheet · 5 columns · 4 data rows")
        self.assertContains(response, f'datetime="{job.created_at.isoformat()}"')
        self.assertContains(response, "Match your workbook's columns to the five")
        self.assertContains(response, f'href="{reverse("imports:standard_template")}?job={job.id}"')

    def test_actions_are_separate_and_preview_is_not_a_link(self):
        job = self.create_job()

        response = self.client.get(self.url(job))

        self.assertContains(response, 'value="suggest"')
        self.assertContains(response, '<span class="button-label">Save Mapping</span>')
        self.assertContains(response, '<div class="mapping-actionbar">')
        # Nothing is saved yet, so the preview action is shown but disabled.
        self.assertContains(
            response,
            '<button class="button button-outline" type="button" disabled aria-describedby="preview-note">Preview Transformed Data</button>',
        )
        self.assertContains(response, "Save a mapping first")
        self.assertContains(response, "Nothing is dropped.")

    def test_saved_mapping_marks_selected_fields_and_step(self):
        job = self.create_job()
        self.post(job, {"record_id": "0"})

        response = self.client.get(self.url(job))

        self.assertEqual(response.content.decode().count('<div class="mapping-choice is-mapped">'), 1)
        self.assertContains(response, '<li class="workflow-step is-done">')
        self.assertContains(response, f'href="{reverse("imports:standardized", args=[job.id])}"')

    def test_results_page_links_to_mapping(self):
        job = self.create_job()

        response = self.client.get(reverse("imports:results", args=[job.id]))

        self.assertContains(response, f'href="{self.url(job)}"')

    def test_unknown_job_returns_404(self):
        response = self.client.get(reverse("imports:mapping", args=[uuid.uuid4()]))

        self.assertEqual(response.status_code, 404)

    def test_failed_job_shows_error_without_form(self):
        job = ImportJob.objects.create(
            original_filename="bad.xlsx", status=ImportJob.Status.FAILED,
            error_message="The file could not be read as an Excel workbook.",
        )

        response = self.client.get(self.url(job))

        self.assertContains(response, "The file could not be read as an Excel workbook.")
        self.assertNotContains(response, "<form")
        self.assertEqual(self.post(job).status_code, 409)

    def test_unreadable_workbook_shows_error_without_form(self):
        job = self.create_job(content=b"PK\x03\x04 not really a workbook")

        with self.assertLogs("imports.services", "ERROR"):
            response = self.client.get(self.url(job))

        self.assertContains(response, "The file could not be read as an Excel workbook.")
        self.assertNotContains(response, "<form")

    # ---- Saving ----

    def test_valid_mapping_is_saved_and_confirmed(self):
        job = self.create_job()
        with job.file.open("rb") as stored:
            original_bytes = stored.read()

        response = self.post(job, {"record_id": "4", "name_or_title": "2", "date": "", "description": "1"})

        self.assertRedirects(response, self.url(job), fetch_redirect_response=False)
        job.refresh_from_db()
        self.assertEqual(job.column_mapping, {
            "template": "standard",
            "template_version": 1,
            "fields": {
                "record_id": {"column": 4, "header": "Ref"},  # the second "Ref" column
                "name_or_title": {"column": 2, "header": "Title"},
                "date": None,
                "category": None,
                "description": {"column": 1, "header": None},  # blank header, by index
            },
            "source_headers": HEADERS,
        })
        self.assertEqual(job.status, ImportJob.Status.PENDING)
        with job.file.open("rb") as stored:
            self.assertEqual(stored.read(), original_bytes)

        page = self.client.get(self.url(job))
        self.assertContains(page, "Mapping saved. Standardized data has not been generated yet")
        self.assertContains(page, '<option value="4" selected>E · Ref</option>')
        self.assertContains(page, '<option value="1" selected>B · Column 2</option>')
        self.assertContains(page, "2 of 5 will be kept as additional columns")

    def test_all_fields_not_mapped_is_a_valid_mapping(self):
        job = self.create_job()

        response = self.post(job, {})

        self.assertEqual(response.status_code, 302)
        job.refresh_from_db()
        self.assertEqual(set(job.column_mapping["fields"].values()), {None})

    # ---- Rejections ----

    def assert_rejected(self, response, job, message):
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "The mapping was not saved.", status_code=400)
        self.assertContains(response, message, status_code=400)
        job.refresh_from_db()
        self.assertIsNone(job.column_mapping)

    def test_out_of_range_index_is_rejected(self):
        job = self.create_job()

        response = self.post(job, {"record_id": "99"})

        self.assert_rejected(response, job, "references column index 99")

    def test_non_numeric_index_is_rejected(self):
        job = self.create_job()

        for value in ("abc", "-1", "1.0"):
            with self.subTest(value=value):
                response = self.post(job, {"record_id": value})
                self.assert_rejected(response, job, "must use a whole-number column index")

    def test_duplicate_source_column_is_rejected(self):
        job = self.create_job()

        response = self.post(job, {"name_or_title": "2", "category": "2"})

        self.assert_rejected(response, job, "Column index 2 is assigned to more than one field")
        self.assertContains(response, '<li class="mapping-row has-error" data-field="name_or_title">', status_code=400)
        self.assertContains(response, '<li class="mapping-row has-error" data-field="category">', status_code=400)
        # The user's choices are kept so they can fix them.
        self.assertContains(response, '<option value="2" selected>C · Title</option>', status_code=400)

    def test_stale_header_reference_is_rejected(self):
        job = self.create_job()
        stale_headers = ["Ref", None, "Name", "Placed", "Ref"]  # the form saw "Name" in column C

        response = self.post(job, {"name_or_title": "2"}, headers=stale_headers)

        self.assert_rejected(response, job, "expects header &#x27;Name&#x27; at column index 2")

    def test_missing_or_malformed_form_headers_are_rejected(self):
        job = self.create_job()

        for raw in ("", "not json", '{"a": 1}'):
            with self.subTest(raw=raw):
                response = self.client.post(self.url(job), {"source_headers": raw, "field_record_id": "0"})
                self.assert_rejected(response, job, "This form is out of date")

    def test_unknown_form_fields_are_ignored(self):
        job = self.create_job()

        response = self.post(job, {"record_id": "0"}, field_amount="2", column_mapping="{}")

        self.assertEqual(response.status_code, 302)
        job.refresh_from_db()
        self.assertEqual(set(job.column_mapping["fields"]), set(STANDARD_TEMPLATE.keys))

    def test_post_requires_csrf_token(self):
        job = self.create_job()
        client = Client(enforce_csrf_checks=True)

        response = client.post(self.url(job), {"source_headers": json.dumps(HEADERS)})

        self.assertEqual(response.status_code, 403)

    # ---- Mappings belong to their own job ----

    def test_saving_one_job_does_not_touch_another(self):
        job_a = self.create_job()
        job_b = self.create_job()

        self.post(job_a, {"record_id": "0"})

        job_b.refresh_from_db()
        self.assertIsNone(job_b.column_mapping)

    def test_form_rendered_for_another_workbook_is_rejected(self):
        job_a = self.create_job()
        other_headers = ["Code", "Name"]
        job_b = self.create_job(content=workbook_bytes(other_headers, [["c1", "n1"]]))

        response = self.post(job_a, {"record_id": "0"}, headers=other_headers)

        self.assert_rejected(response, job_a, "expects header &#x27;Code&#x27; at column index 0")
        job_b.refresh_from_db()
        self.assertIsNone(job_b.column_mapping)

    def test_saved_mapping_that_no_longer_matches_is_not_prefilled(self):
        job = self.create_job()
        job.column_mapping = {
            "template": "standard", "template_version": 1,
            "fields": {"record_id": {"column": 0, "header": "Other job's header"}},
            "source_headers": ["Other job's header"],
        }
        job.save()

        response = self.client.get(self.url(job))

        self.assertContains(response, "no longer matches this workbook")
        self.assertNotContains(response, " selected>")


class MappingHelperTests(TestCase):
    def test_record_round_trip_and_version_check(self):
        mapping = {"date": {"column": 3, "header": "Placed"}}

        record = build_mapping_record(mapping, HEADERS)

        self.assertEqual(mapping_from_record(record), mapping)
        self.assertIsNone(mapping_from_record({**record, "template_version": 99}))
        self.assertIsNone(mapping_from_record(None))
        self.assertIsNone(mapping_from_record({"template": "standard"}))

    def test_unmapped_columns(self):
        mapping = {"record_id": {"column": 0, "header": "Ref"}, "date": {"column": 3, "header": "Placed"}}

        self.assertEqual(unmapped_columns(mapping, 5), [1, 2, 4])

    def test_column_samples_are_distinct_non_blank_and_limited(self):
        sheet = SheetData("S", ["A", "B"], [
            (2, ["a", None]), (3, ["a", " "]), (4, ["b", 1.0]), (5, ["c", None]), (6, ["d", True]),
        ])

        self.assertEqual(column_samples(sheet), [["a", "b", "c"], ["1", "true"]])
