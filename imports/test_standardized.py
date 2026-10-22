import datetime
import io
import json
import shutil
import tempfile
import uuid

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .models import ImportJob
from .transform import build_mapping_record

TEMP_MEDIA_ROOT = tempfile.mkdtemp()

HEADERS = ["Ref", None, "Title", "Placed", "Notes"]
ROWS = [
    ["R-1", "x", "First", datetime.date(2026, 1, 2), "alpha"],
    ["R-2", None, "Second", "01/02/2026", "beta"],      # ambiguous date text
    ["R-3", "y", "Third", None, "gamma"],
    ["R-4", None, "Fourth", "2026-03-04", "delta"],     # ISO date text
]
MAPPING = {
    "record_id": {"column": 0, "header": "Ref"},
    "name_or_title": {"column": 2, "header": "Title"},
    "date": {"column": 3, "header": "Placed"},
}


def workbook_bytes(headers=HEADERS, rows=ROWS):
    workbook = Workbook()
    for row in [headers, *rows]:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class StandardizedDataTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def create_job(self, mapping=MAPPING, content=None, **kwargs):
        job = ImportJob(original_filename="data.xlsx", **kwargs)
        job.file.save("ignored.xlsx", ContentFile(content or workbook_bytes()), save=False)
        if mapping is not None:
            job.column_mapping = build_mapping_record(mapping, HEADERS)
        job.save()
        return job

    def page(self, job):
        return self.client.get(reverse("imports:standardized", args=[job.id]))

    def rows(self, job, **params):
        return self.client.get(reverse("imports:standardized_rows", args=[job.id]), params)

    # ---- Page ----

    def test_page_shows_mapping_used_and_loads_rows(self):
        job = self.create_job()

        response = self.page(job)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<div class="theme-brand">')
        self.assertContains(response, f'data-rows-url="{reverse("imports:standardized_rows", args=[job.id])}"')
        self.assertContains(response, "<dd>3 of 5</dd>")  # mapped fields
        self.assertContains(response, "<dd>2</dd>")  # additional columns
        self.assertContains(response, '<span class="mapping-used-source">A · Ref</span>')
        self.assertContains(response, f'href="{reverse("imports:mapping", args=[job.id])}"')
        self.assertContains(response, "core/js/results.js")

    def test_page_without_saved_mapping_points_to_mapping(self):
        job = self.create_job(mapping=None)

        response = self.page(job)

        self.assertContains(response, "No mapping saved yet")
        self.assertNotContains(response, "data-rows-url")
        self.assertNotContains(response, "core/js/results.js")

    def test_failed_job_shows_error(self):
        job = ImportJob.objects.create(
            original_filename="bad.xlsx", status=ImportJob.Status.FAILED, error_message="Bad workbook."
        )

        response = self.page(job)

        self.assertContains(response, "Bad workbook.")
        self.assertNotContains(response, "data-rows-url")

    def test_unknown_job_returns_404(self):
        self.assertEqual(self.client.get(reverse("imports:standardized", args=[uuid.uuid4()])).status_code, 404)
        self.assertEqual(self.client.get(reverse("imports:standardized_rows", args=[uuid.uuid4()])).status_code, 404)

    # ---- Rows ----

    def test_rows_are_transformed_with_additional_columns_preserved(self):
        job = self.create_job()

        data = self.rows(job).json()

        self.assertEqual(
            [(c["label"], c["kind"], c["note"]) for c in data["columns"]],
            [
                ("Identifier", "template", "From A"),
                ("Name or Title", "template", "From C"),
                ("Date", "template", "From D"),
                ("Category", "template", "Not mapped"),
                ("Description", "template", "Not mapped"),
                ("Column 2", "additional", "Additional · B"),
                ("Notes", "additional", "Additional · E"),
            ],
        )
        self.assertEqual(data["rows"][0], ["R-1", "First", "2026-01-02", None, None, "x", "alpha"])
        self.assertEqual(data["rows"][3][2], "2026-03-04")
        self.assertEqual(data["row_numbers"], [2, 3, 4, 5])
        self.assertEqual(data["total_rows"], 4)
        self.assertEqual((data["template"], data["template_version"]), ("standard", 1))

    def test_conversion_issues_keep_the_original_value(self):
        job = self.create_job()

        data = self.rows(job).json()

        self.assertIsNone(data["rows"][1][2])  # the date column shows no invented value
        self.assertEqual(data["issues"], [{
            "row": 1, "column": 2, "code": "invalid_date",
            "message": "Unrecognized date format. Only Excel date cells and YYYY-MM-DD text are accepted.",
            "value": "01/02/2026",
        }])
        self.assertEqual((data["issue_total"], data["issue_rows"]), (1, 1))
        self.assertEqual(data["issue_summary"], [{"field": "date", "label": "Date", "code": "invalid_date", "count": 1}])

    def test_issues_filter_search_and_sort(self):
        job = self.create_job()

        only_issues = self.rows(job, issues="1").json()
        searched = self.rows(job, q="gamma").json()
        sorted_desc = self.rows(job, sort=1, dir="desc").json()

        self.assertEqual((only_issues["row_numbers"], only_issues["total_rows"]), ([3], 4))
        self.assertTrue(only_issues["only_issues"])
        self.assertEqual(searched["row_numbers"], [4])
        self.assertEqual([row[1] for row in sorted_desc["rows"]], ["Third", "Second", "Fourth", "First"])

    def test_workbook_is_unchanged(self):
        job = self.create_job()
        with job.file.open("rb") as stored:
            before = stored.read()

        self.rows(job)

        with job.file.open("rb") as stored:
            self.assertEqual(stored.read(), before)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.PENDING)

    def test_missing_mapping_is_rejected(self):
        response = self.rows(self.create_job(mapping=None))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "no_mapping")

    def test_stale_mapping_is_rejected(self):
        job = self.create_job(content=workbook_bytes(headers=["Code", None, "Title", "Placed", "Notes"]))

        response = self.rows(job)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "stale_mapping")

    def test_failed_job_and_invalid_params_are_rejected(self):
        failed = self.create_job(status=ImportJob.Status.FAILED)
        job = self.create_job()

        self.assertEqual(self.rows(failed).json()["code"], "job_failed")
        self.assertEqual(self.rows(job, page="0").status_code, 400)
        self.assertEqual(self.client.post(reverse("imports:standardized_rows", args=[job.id])).status_code, 405)

    # ---- Link from the mapping page ----

    def test_mapping_page_links_to_preview_only_after_saving(self):
        unsaved = self.create_job(mapping=None)
        saved = self.create_job()

        before = self.client.get(reverse("imports:mapping", args=[unsaved.id]))
        after = self.client.get(reverse("imports:mapping", args=[saved.id]))

        self.assertContains(before, "disabled aria-describedby=\"preview-note\">Preview Transformed Data</button>")
        self.assertContains(before, "Save a mapping first")
        self.assertContains(
            after,
            f'<a class="button button-outline" href="{reverse("imports:standardized", args=[saved.id])}" '
            'aria-describedby="preview-note">Preview Transformed Data</a>',
        )
