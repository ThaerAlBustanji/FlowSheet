import io
import re
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from imports.models import ImportJob


class HealthCheckTests(TestCase):
    def test_health_returns_200(self):
        response = self.client.get(reverse("core:health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


class DashboardTests(TestCase):
    def test_dashboard_renders_upload_form(self):
        response = self.client.get(reverse("core:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "core/dashboard.html")
        self.assertContains(response, 'id="upload-form"')
        self.assertContains(response, f'data-upload-url="{reverse("imports:upload")}"')
        self.assertContains(response, 'data-max-size="10485760"')
        self.assertContains(response, "up to 10.0")
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, '<span class="button-label">Upload File</span>')
        self.assertNotContains(response, "Upload and preview")

    def test_dashboard_has_no_inline_data_preview(self):
        response = self.client.get(reverse("core:dashboard"))

        self.assertNotContains(response, "Data preview")
        self.assertNotContains(response, 'id="preview-table"')
        self.assertNotContains(response, "core/js/data-table.js")

    def test_shared_scripts_load_before_dashboard_script(self):
        html = self.client.get(reverse("core:dashboard")).content.decode()

        self.assertLess(html.index("core/js/api.js"), html.index("core/js/dashboard.js"))

    def test_job_url_templates_match_real_routes(self):
        response = self.client.get(reverse("core:dashboard"))

        placeholder = "00000000-0000-0000-0000-000000000000"
        self.assertContains(
            response, f'data-analyze-url="{reverse("imports:analyze", args=[placeholder])}"'
        )
        self.assertContains(
            response, f'data-results-url="{reverse("imports:results", args=[placeholder])}"'
        )
        # After a successful upload the script fills in this link; it never navigates by itself.
        self.assertContains(response, '<div id="upload-success" class="upload-success" role="status" aria-live="polite" hidden>')
        self.assertContains(response, '<a id="upload-success-link" class="button button-outline" href="#">View Contents</a>')

    def test_sidebar_marks_dashboard_as_active_page(self):
        response = self.client.get(reverse("core:dashboard"))

        self.assertContains(
            response,
            f'<a class="nav-link is-active" href="{reverse("core:dashboard")}" aria-current="page">',
        )
        self.assertContains(response, f'<a class="nav-link" href="{reverse("imports:standard_template")}">')

    def test_brand_theme_and_primary_upload_button(self):
        response = self.client.get(reverse("core:dashboard"))

        self.assertContains(response, '<div class="theme-brand">')
        self.assertContains(response, 'id="upload-button" class="button button-brand"')
        self.assertContains(response, 'aria-label="Remove selected file"')


class DashboardRecentImportsTests(TestCase):
    def recent_section(self, response):
        html = response.content.decode()
        start = html.index('aria-labelledby="recent-title"')
        return html[start:html.index("</section>", start)]

    def test_empty_state_when_there_are_no_imports(self):
        section = self.recent_section(self.client.get(reverse("core:dashboard")))

        self.assertIn('<div id="recent-empty" class="empty-state">', section)
        self.assertIn("No imports yet", section)
        self.assertIn('<ul id="recent-list" class="recent-list" data-limit="8" hidden>', section)

    def test_lists_imports_newest_first_with_metadata_and_view_link(self):
        older = ImportJob.objects.create(original_filename="older.xlsx")
        newer = ImportJob.objects.create(original_filename="newer.xlsx", status=ImportJob.Status.COMPLETED)

        section = self.recent_section(self.client.get(reverse("core:dashboard")))

        self.assertLess(section.index("newer.xlsx"), section.index("older.xlsx"))
        self.assertIn('<div id="recent-empty" class="empty-state" hidden>', section)
        self.assertIn('status-uploaded">Uploaded</span>', section)
        self.assertIn('status-completed">Completed</span>', section)
        self.assertIn(f'datetime="{older.created_at.isoformat()}"', section)
        for job in (older, newer):
            self.assertIn(f'href="{reverse("imports:results", args=[job.id])}"', section)
        self.assertEqual(section.count(">View Contents</a>"), 2)

    def test_failed_import_has_no_view_contents_action(self):
        failed = ImportJob.objects.create(
            original_filename="broken.xlsx", status=ImportJob.Status.FAILED, error_message="Bad file."
        )

        section = self.recent_section(self.client.get(reverse("core:dashboard")))

        self.assertIn('status-failed">Failed</span>', section)
        self.assertNotIn(reverse("imports:results", args=[failed.id]), section)
        self.assertNotIn("View Contents", section)
        self.assertNotIn("Bad file.", section)

    def test_list_is_limited_and_filenames_are_escaped(self):
        for index in range(10):
            ImportJob.objects.create(original_filename=f"file-{index}.xlsx")
        ImportJob.objects.create(original_filename="<b>x</b>.xlsx")

        section = self.recent_section(self.client.get(reverse("core:dashboard")))

        self.assertEqual(section.count('<li class="recent-item">'), 8)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;.xlsx", section)
        self.assertNotIn("<b>x</b>", section)


TEMP_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class DashboardUploadFlowTests(TestCase):
    """Exercise the same requests the dashboard script makes, with CSRF enforced."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def make_upload(self):
        workbook = Workbook()
        workbook.active.append(["Name", "Amount"])
        workbook.active.append(["Alice", 10])
        buffer = io.BytesIO()
        workbook.save(buffer)
        return SimpleUploadedFile("sales.xlsx", buffer.getvalue())

    def page_csrf_token(self):
        page = self.client.get(reverse("core:dashboard"))
        match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())
        return match.group(1)

    def test_upload_with_page_csrf_token_then_analyze(self):
        token = self.page_csrf_token()

        upload = self.client.post(
            reverse("imports:upload"),
            {"file": self.make_upload()},
            headers={"X-CSRFToken": token},
        )
        self.assertEqual(upload.status_code, 201)

        analysis = self.client.get(reverse("imports:analyze", args=[upload.json()["id"]]))
        self.assertEqual(analysis.status_code, 200)
        self.assertEqual(analysis.json()["headers"], ["Name", "Amount"])

    def test_uploaded_file_is_listed_without_cell_values(self):
        token = self.page_csrf_token()
        upload = self.client.post(
            reverse("imports:upload"), {"file": self.make_upload()}, headers={"X-CSRFToken": token}
        )
        job_id = upload.json()["id"]

        html = self.client.get(reverse("core:dashboard")).content.decode()
        start = html.index('aria-labelledby="recent-title"')
        section = html[start:html.index("</section>", start)]

        self.assertIn("sales.xlsx", section)
        self.assertIn(f'href="{reverse("imports:results", args=[job_id])}"', section)
        for cell_value in ("Name", "Amount", "Alice"):
            self.assertNotIn(cell_value, section)

    def test_upload_without_csrf_token_is_rejected(self):
        self.client.get(reverse("core:dashboard"))

        response = self.client.post(reverse("imports:upload"), {"file": self.make_upload()})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ImportJob.objects.exists())
