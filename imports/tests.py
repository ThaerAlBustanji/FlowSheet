import datetime
import io
import shutil
import tempfile
import uuid
import zipfile
from unittest import mock

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .models import ImportJob


class ImportJobModelTests(TestCase):
    def test_defaults(self):
        job = ImportJob.objects.create(original_filename="sales.xlsx")
        job.refresh_from_db()

        self.assertIsInstance(job.id, uuid.UUID)
        self.assertEqual(job.status, ImportJob.Status.PENDING)
        self.assertEqual(job.error_message, "")
        self.assertIsNotNone(job.created_at)
        self.assertIsNotNone(job.updated_at)

    def test_each_job_gets_a_unique_uuid(self):
        first = ImportJob.objects.create(original_filename="a.xlsx")
        second = ImportJob.objects.create(original_filename="b.xlsx")

        self.assertNotEqual(first.id, second.id)

    def test_duplicate_uuid_is_rejected(self):
        job = ImportJob.objects.create(original_filename="a.xlsx")

        with self.assertRaises(IntegrityError):
            ImportJob.objects.bulk_create([ImportJob(id=job.id, original_filename="b.xlsx")])

    def test_status_choices(self):
        self.assertEqual(
            ImportJob.Status.values,
            ["pending", "processing", "completed", "failed"],
        )

    def test_invalid_status_is_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            ImportJob.objects.create(original_filename="a.xlsx", status="unknown")

    def test_empty_filename_is_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            ImportJob.objects.create(original_filename="")


def make_xlsx_bytes():
    """Return a minimal ZIP archive, matching the .xlsx container format."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
    return buffer.getvalue()


XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMP_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class UploadEndpointTests(TestCase):
    url = reverse("imports:upload")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def upload(self, name, content):
        return self.client.post(
            self.url, {"file": SimpleUploadedFile(name, content, XLSX_CONTENT_TYPE)}
        )

    def test_valid_xlsx_creates_pending_job(self):
        response = self.upload("Q1 Sales.xlsx", make_xlsx_bytes())

        self.assertEqual(response.status_code, 201)
        data = response.json()
        job = ImportJob.objects.get(id=data["id"])
        self.assertEqual(data["original_filename"], "Q1 Sales.xlsx")
        self.assertEqual(data["status"], "pending")
        self.assertEqual(job.status, ImportJob.Status.PENDING)
        # Stored under a server-generated name, not the client filename.
        self.assertEqual(job.file.name, f"imports/{job.id}.xlsx")

    def test_invalid_extension_is_rejected(self):
        response = self.upload("data.csv", make_xlsx_bytes())

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "invalid_extension")
        self.assertFalse(ImportJob.objects.exists())

    def test_empty_file_is_rejected(self):
        response = self.upload("empty.xlsx", b"")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "empty")
        self.assertFalse(ImportJob.objects.exists())

    def test_file_over_size_limit_is_rejected(self):
        content = make_xlsx_bytes()
        content += b"\x00" * (settings.IMPORT_MAX_UPLOAD_SIZE - len(content) + 1)

        response = self.upload("huge.xlsx", content)

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["code"], "too_large")
        self.assertFalse(ImportJob.objects.exists())


def make_workbook_bytes(rows, title="Sales"):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = title
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class AnalyzeEndpointTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def create_job(self, content, status=ImportJob.Status.PENDING):
        job = ImportJob(original_filename="data.xlsx", status=status)
        job.file.save("ignored.xlsx", ContentFile(content), save=True)
        return job

    def analyze(self, job_id):
        return self.client.get(reverse("imports:analyze", args=[job_id]))

    def test_valid_workbook_returns_structure(self):
        rows = [["Name", "Amount", "Date"]]
        rows += [[f"Person {i}", i * 10, datetime.date(2026, 1, i)] for i in range(1, 8)]
        rows.insert(3, [None, None, None])  # blank rows are not counted
        job = self.create_job(make_workbook_bytes(rows))

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["id"], str(job.id))
        self.assertEqual(data["worksheet"], "Sales")
        self.assertEqual(data["headers"], ["Name", "Amount", "Date"])
        self.assertEqual(data["row_count"], 7)
        self.assertEqual(len(data["sample_rows"]), 5)
        self.assertEqual(data["sample_rows"][0], ["Person 1", 10, "2026-01-01T00:00:00"])
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.PENDING)

    def test_header_only_workbook_has_no_data_rows(self):
        job = self.create_job(make_workbook_bytes([["Name", "Amount"]]))

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["row_count"], 0)
        self.assertEqual(response.json()["sample_rows"], [])

    def test_empty_worksheet_is_rejected(self):
        job = self.create_job(make_workbook_bytes([]))

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "empty_worksheet")
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.PENDING)

    def test_missing_headers_are_rejected(self):
        job = self.create_job(make_workbook_bytes([[None, None], ["Alice", 10]]))

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "missing_headers")

    def test_malformed_xlsx_marks_job_failed_without_internal_details(self):
        # A ZIP archive that passes the upload signature check but is not a workbook.
        job = self.create_job(make_xlsx_bytes())

        with self.assertLogs("imports.services", level="ERROR"):
            response = self.analyze(job.id)

        message = "The file could not be read as an Excel workbook."
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": message, "code": "invalid_workbook"})
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertEqual(job.error_message, message)

    def test_unreadable_content_marks_job_failed_without_internal_details(self):
        job = self.create_job(make_workbook_bytes([["Name"], ["Alice"]]))

        with mock.patch(
            "imports.services._inspect_active_sheet",
            side_effect=RuntimeError("internal detail C:/secret/path"),
        ), self.assertLogs("imports.services", level="ERROR"):
            response = self.analyze(job.id)

        message = "The worksheet content could not be read."
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": message, "code": "unreadable_content"})
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertEqual(job.error_message, message)

    def test_missing_stored_file_marks_job_failed(self):
        job = self.create_job(make_workbook_bytes([["Name"], ["Alice"]]))
        job.file.storage.delete(job.file.name)

        with self.assertLogs("imports.views", level="ERROR"):
            response = self.analyze(job.id)

        message = "The stored file for this import job is missing."
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"error": message, "code": "file_missing"})
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertEqual(job.error_message, message)

    def test_unknown_job_returns_404_without_changing_jobs(self):
        job = self.create_job(make_xlsx_bytes())

        response = self.analyze(uuid.uuid4())

        self.assertEqual(response.status_code, 404)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.PENDING)

    def test_non_pending_job_is_rejected_and_not_marked_failed(self):
        job = self.create_job(make_xlsx_bytes(), status=ImportJob.Status.COMPLETED)

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "job_not_pending")
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.COMPLETED)
        self.assertEqual(job.error_message, "")

    def test_job_without_file_is_rejected(self):
        job = ImportJob.objects.create(original_filename="data.xlsx")

        response = self.analyze(job.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "no_file")


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class RowsEndpointTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def create_job(self, rows, status=ImportJob.Status.PENDING):
        content = rows if isinstance(rows, bytes) else make_workbook_bytes(rows)
        job = ImportJob(original_filename="data.xlsx", status=status)
        job.file.save("ignored.xlsx", ContentFile(content), save=True)
        return job

    def get_rows(self, job_id, **params):
        return self.client.get(reverse("imports:rows", args=[job_id]), params)

    def numbered_rows(self, count):
        return [["Name", "Amount"]] + [[f"Person {i}", i] for i in range(1, count + 1)]

    # ---- Columns and alignment ----

    def test_blank_headers_and_extra_columns_keep_alignment(self):
        job = self.create_job([
            ["Name", None, "Amount"],
            ["Alice", "x", 10, None, "extra"],
            [None, None, None],
            ["Bob", None, 20],
        ])

        response = self.get_rows(job.id)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            [(c["index"], c["header"], c["label"]) for c in data["columns"]],
            [(0, "Name", "Name"), (1, None, "Column 2"), (2, "Amount", "Amount"),
             (3, None, "Column 4"), (4, None, "Column 5")],
        )
        self.assertEqual(data["rows"], [
            ["Alice", "x", 10, None, "extra"],
            ["Bob", None, 20, None, None],
        ])
        # The blank Excel row 3 is skipped, but row numbers still match the sheet.
        self.assertEqual(data["row_numbers"], [2, 4])
        self.assertEqual(data["total_rows"], 2)
        self.assertEqual(data["worksheet"], "Sales")

    def test_values_are_returned_as_stored(self):
        job = self.create_job([
            ["Date", "Flag", "Code"],
            [datetime.date(2026, 1, 2), True, "007"],
        ])

        data = self.get_rows(job.id).json()

        self.assertEqual(data["rows"], [["2026-01-02T00:00:00", True, "007"]])

    # ---- Pagination ----

    def test_pagination_boundaries(self):
        job = self.create_job(self.numbered_rows(120))

        first = self.get_rows(job.id).json()
        last = self.get_rows(job.id, page=3).json()

        self.assertEqual((first["page"], first["page_size"], first["num_pages"]), (1, 50, 3))
        self.assertEqual(len(first["rows"]), 50)
        self.assertEqual(first["row_numbers"][0], 2)
        self.assertEqual(len(last["rows"]), 20)
        self.assertEqual(last["rows"][-1], ["Person 120", 120])
        self.assertEqual(last["row_numbers"][-1], 121)
        self.assertEqual(self.get_rows(job.id, page=4).json()["code"], "invalid_page")

    def test_page_size_is_capped(self):
        job = self.create_job(self.numbered_rows(150))

        data = self.get_rows(job.id, page_size=500).json()

        self.assertEqual(data["page_size"], 100)
        self.assertEqual(len(data["rows"]), 100)

    # ---- Search ----

    def test_search_is_case_insensitive_across_columns(self):
        job = self.create_job([
            ["Name", "City", "Score"],
            ["Alice", "Paris", 1.5],
            ["Bob", "Alice Springs", 2],
            ["Carol", "Rome", 3],
        ])

        data = self.get_rows(job.id, q="ALICE").json()
        number_match = self.get_rows(job.id, q="1.5").json()

        self.assertEqual([row[0] for row in data["rows"]], ["Alice", "Bob"])
        self.assertEqual((data["matching_rows"], data["total_rows"]), (2, 3))
        self.assertEqual(data["row_numbers"], [2, 3])
        self.assertEqual([row[0] for row in number_match["rows"]], ["Alice"])

    def test_search_runs_before_pagination(self):
        rows = [["Name", "Group"]]
        rows += [[f"P{i}", "even" if i % 2 == 0 else "odd"] for i in range(1, 121)]
        job = self.create_job(rows)

        data = self.get_rows(job.id, q="even", page=2).json()

        self.assertEqual((data["matching_rows"], data["num_pages"]), (60, 2))
        self.assertEqual(len(data["rows"]), 10)
        self.assertTrue(all(row[1] == "even" for row in data["rows"]))

    def test_search_with_no_matches_returns_empty_first_page(self):
        job = self.create_job(self.numbered_rows(3))

        data = self.get_rows(job.id, q="nothing like this").json()

        self.assertEqual((data["rows"], data["matching_rows"], data["num_pages"]), ([], 0, 1))

    # ---- Sorting ----

    def test_sorting_ascending_and_descending_with_blanks_last(self):
        job = self.create_job([
            ["Name", "Amount"],
            ["a", 10],
            ["b", None],
            ["c", 2],
            ["d", 100],
        ])

        ascending = self.get_rows(job.id, sort=1).json()
        descending = self.get_rows(job.id, sort=1, dir="desc").json()

        self.assertEqual([row[0] for row in ascending["rows"]], ["c", "a", "d", "b"])
        self.assertEqual(ascending["row_numbers"], [4, 2, 5, 3])
        self.assertEqual((ascending["sort"], ascending["dir"]), (1, "asc"))
        self.assertEqual([row[0] for row in descending["rows"]], ["d", "a", "c", "b"])

    def test_text_sort_is_natural_case_insensitive_and_stable(self):
        job = self.create_job([["Item"], ["item 10"], ["Item 2"], ["apple"], ["item 2"]])

        data = self.get_rows(job.id, sort=0).json()

        self.assertEqual(data["row_numbers"], [4, 3, 5, 2])

    def test_dates_sort_chronologically(self):
        job = self.create_job([
            ["When"],
            [datetime.date(2026, 3, 1)],
            [datetime.date(2025, 12, 31)],
            [datetime.date(2026, 1, 15)],
        ])

        data = self.get_rows(job.id, sort=0, dir="desc").json()

        self.assertEqual(data["columns"][0]["type"], "date")
        self.assertEqual(data["row_numbers"], [2, 4, 3])

    def test_mixed_and_empty_columns_are_not_sortable(self):
        job = self.create_job([
            ["Mixed", "Empty", "Value"],
            [1, None, "x"],
            ["N/A", None, "y"],
        ])

        data = self.get_rows(job.id).json()
        response = self.get_rows(job.id, sort=0)

        self.assertEqual(
            [(c["type"], c["sortable"]) for c in data["columns"]],
            [("mixed", False), ("empty", False), ("text", True)],
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "invalid_sort")
        self.assertEqual(self.get_rows(job.id, sort=1).status_code, 400)

    # ---- Invalid parameters ----

    def test_invalid_parameters_are_rejected(self):
        job = self.create_job(self.numbered_rows(3))
        cases = [
            ({"page": "0"}, "invalid_page"),
            ({"page": "abc"}, "invalid_page"),
            ({"page": "2"}, "invalid_page"),
            ({"page_size": "0"}, "invalid_page_size"),
            ({"page_size": "ten"}, "invalid_page_size"),
            ({"sort": "-1"}, "invalid_sort"),
            ({"sort": "9"}, "invalid_sort"),
            ({"sort": "name"}, "invalid_sort"),
            ({"sort": "0", "dir": "up"}, "invalid_sort"),
            ({"q": "x" * 201}, "invalid_query"),
        ]
        for params, code in cases:
            with self.subTest(params=params):
                response = self.get_rows(job.id, **params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], code)

    # ---- Job and file errors ----

    def test_unknown_job_returns_404(self):
        self.assertEqual(self.get_rows(uuid.uuid4()).status_code, 404)

    def test_failed_job_is_rejected(self):
        job = self.create_job(self.numbered_rows(2), status=ImportJob.Status.FAILED)

        response = self.get_rows(job.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "job_failed")

    def test_job_without_file_is_rejected(self):
        job = ImportJob.objects.create(original_filename="data.xlsx")

        response = self.get_rows(job.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "no_file")

    def test_missing_file_marks_job_failed_without_exposing_paths(self):
        job = self.create_job(self.numbered_rows(2))
        job.file.storage.delete(job.file.name)

        with self.assertLogs("imports.views", "ERROR"):
            response = self.get_rows(job.id)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json(),
            {"error": "The stored file for this import job is missing.", "code": "file_missing"},
        )
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)

    def test_unreadable_workbook_is_rejected_without_internal_details(self):
        job = self.create_job(make_xlsx_bytes())

        with self.assertLogs("imports.services", "ERROR"):
            response = self.get_rows(job.id)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json(),
            {"error": "The file could not be read as an Excel workbook.", "code": "invalid_workbook"},
        )

    def test_rows_endpoint_does_not_modify_the_stored_file(self):
        job = self.create_job(self.numbered_rows(5))
        with job.file.open("rb") as stored:
            before = stored.read()

        self.get_rows(job.id, q="Person", sort=1, dir="desc")

        with job.file.open("rb") as stored:
            self.assertEqual(stored.read(), before)

    def test_completed_job_rows_can_still_be_read(self):
        job = self.create_job(self.numbered_rows(2), status=ImportJob.Status.COMPLETED)

        self.assertEqual(self.get_rows(job.id).status_code, 200)


class ResultsPageTests(TestCase):
    def test_results_page_renders_shell_for_job(self):
        job = ImportJob.objects.create(original_filename="<b>Q1</b>.xlsx", file="imports/x.xlsx")

        response = self.client.get(reverse("imports:results", args=[job.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "imports/results.html")
        self.assertContains(response, f'data-rows-url="{reverse("imports:rows", args=[job.id])}"')
        self.assertContains(response, "&lt;b&gt;Q1&lt;/b&gt;.xlsx")
        self.assertNotContains(response, "<b>Q1</b>")
        self.assertContains(response, "core/js/results.js")

    def test_failed_job_shows_error_without_loading_rows(self):
        job = ImportJob.objects.create(
            original_filename="bad.xlsx",
            status=ImportJob.Status.FAILED,
            error_message="The file could not be read as an Excel workbook.",
        )

        response = self.client.get(reverse("imports:results", args=[job.id]))

        self.assertContains(response, "The file could not be read as an Excel workbook.")
        self.assertNotContains(response, "data-rows-url")
        self.assertNotContains(response, "core/js/results.js")
        self.assertNotContains(response, "Map to Standard Template")

    def test_header_has_back_link_upload_time_and_mapping_action(self):
        job = ImportJob.objects.create(original_filename="sales.xlsx", file="imports/x.xlsx")

        response = self.client.get(reverse("imports:results", args=[job.id]))

        self.assertContains(response, '<div class="theme-brand">')
        self.assertContains(response, f'<a class="back-link" href="{reverse("core:dashboard")}">')
        self.assertContains(response, f'datetime="{job.created_at.isoformat()}"')
        mapping_link = f'<a class="button button-brand workbook-action" href="{reverse("imports:mapping", args=[job.id])}">'
        self.assertContains(response, mapping_link)
        self.assertContains(response, "Map to Standard Template")
        # The mapping action sits in the header, before the data table.
        html = response.content.decode()
        self.assertLess(html.index(mapping_link), html.index('id="results-table"'))

    def test_summary_cards_and_table_states_are_present(self):
        job = ImportJob.objects.create(original_filename="sales.xlsx", file="imports/x.xlsx")

        response = self.client.get(reverse("imports:results", args=[job.id]))

        for element_id in ("stat-worksheet", "stat-columns", "stat-rows", "results-search", "results-summary"):
            self.assertContains(response, f'id="{element_id}"')
        # Values are filled in from the rows endpoint, never hardcoded.
        self.assertContains(response, '<dd id="stat-worksheet">—</dd>')
        # The error box and pagination start hidden; retry and back are hidden until an error needs them.
        self.assertContains(response, 'id="results-error" class="status is-error results-error" role="alert" hidden')
        self.assertContains(response, 'id="results-retry" class="button button-outline button-small" type="button" hidden')
        self.assertContains(response, 'id="pagination" class="pagination" aria-label="Pagination" hidden')

    def test_hidden_attribute_always_wins_in_shared_styles(self):
        css = (settings.BASE_DIR / "core/static/core/css/dashboard.css").read_text(encoding="utf-8")

        self.assertIn("[hidden] {\n  display: none !important;\n}", css)

    def test_unknown_job_returns_404(self):
        response = self.client.get(reverse("imports:results", args=[uuid.uuid4()]))

        self.assertEqual(response.status_code, 404)
