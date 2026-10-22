from unittest import mock

from django.test import TestCase
from django.urls import reverse

from .standard_template import (
    FIELD_TYPE_HINTS,
    FIELD_TYPE_LABELS,
    STANDARD_TEMPLATE,
    SUPPORTED_FIELD_TYPES,
    Template,
    TemplateField,
)


class StandardTemplatePageTests(TestCase):  # the dashboard (checked for nav state) queries imports
    url = reverse("imports:standard_template")

    def test_page_renders_every_field_in_order_from_the_definition(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "imports/standard_template.html")
        html = response.content.decode()
        positions = []
        for field in STANDARD_TEMPLATE.fields:
            with self.subTest(field=field.key):
                self.assertIn(f'<span class="field-label">{field.label}</span>', html)
                self.assertIn(f'<code class="field-key">{field.key}</code>', html)
                self.assertIn(field.description, html)
                positions.append(html.index(f'<code class="field-key">{field.key}</code>'))
        self.assertEqual(positions, sorted(positions))

    def test_expected_fields_and_types_are_shown(self):
        response = self.client.get(self.url)
        rows = [
            ("Identifier", "record_id", "Text"),
            ("Name or Title", "name_or_title", "Text"),
            ("Date", "date", "Date"),
            ("Category", "category", "Text"),
            ("Description", "description", "Text"),
        ]
        html = response.content.decode()
        for label, key, type_label in rows:
            with self.subTest(key=key):
                start = html.index(f'<code class="field-key">{key}</code>')
                row_html = html[start:html.index("</tr>", start)]
                self.assertIn(f">{type_label}</span>", row_html)
                self.assertIn("Optional", row_html)
        self.assertNotContains(response, "badge-required")

    def test_explains_optional_fields_and_preserved_columns(self):
        response = self.client.get(self.url)

        self.assertContains(response, "Fields are optional")
        self.assertContains(response, "kept as additional columns")
        self.assertContains(response, "never modified")
        self.assertContains(response, f"<code>{STANDARD_TEMPLATE.key}</code>")

    def test_page_is_read_only(self):
        response = self.client.get(self.url)

        for control in ("<form", "<input", "<textarea", "<select", "<button"):
            with self.subTest(control=control):
                self.assertNotContains(response, control)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_navigation_link_is_active_only_on_this_page(self):
        page = self.client.get(self.url)
        dashboard = self.client.get(reverse("core:dashboard"))

        self.assertContains(
            page, f'<a class="nav-link is-active" href="{self.url}" aria-current="page">'
        )
        self.assertContains(dashboard, f'<a class="nav-link" href="{self.url}">')

    def test_template_values_are_escaped(self):
        unsafe = Template(
            key="standard",
            version=1,
            fields=(TemplateField(
                key="record_id",
                label="<script>alert(1)</script>",
                type="text",
                description='<img src=x onerror="alert(1)">',
            ),),
        )

        with mock.patch("imports.views.STANDARD_TEMPLATE", unsafe):
            response = self.client.get(self.url)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertNotContains(response, "<img src=x")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")

    def start_mapping_href(self, response):
        html = response.content.decode()
        start = html.index('<div class="template-cta">')
        return html[start:html.index("</div>", start)].split('href="')[1].split('"')[0]

    def test_start_mapping_goes_to_dashboard_without_workbook_context(self):
        response = self.client.get(self.url)

        self.assertEqual(self.start_mapping_href(response), reverse("core:dashboard"))
        self.assertContains(response, "Choose a workbook on the dashboard")

    def test_start_mapping_goes_to_mapping_page_for_a_valid_workbook(self):
        from imports.models import ImportJob

        job = ImportJob.objects.create(original_filename="<b>staff</b>.xlsx", file="imports/x.xlsx")

        response = self.client.get(self.url, {"job": str(job.id)})

        self.assertEqual(self.start_mapping_href(response), reverse("imports:mapping", args=[job.id]))
        self.assertContains(response, "For &lt;b&gt;staff&lt;/b&gt;.xlsx")

    def test_invalid_or_unusable_workbook_context_falls_back_to_dashboard(self):
        import uuid

        from imports.models import ImportJob

        failed = ImportJob.objects.create(
            original_filename="bad.xlsx", file="imports/x.xlsx", status=ImportJob.Status.FAILED
        )
        no_file = ImportJob.objects.create(original_filename="empty.xlsx")
        for value in ("not-a-uuid", str(uuid.uuid4()), str(failed.id), str(no_file.id), ""):
            with self.subTest(job=value):
                response = self.client.get(self.url, {"job": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.start_mapping_href(response), reverse("core:dashboard"))

    def test_example_uses_template_field_labels(self):
        response = self.client.get(self.url)

        for key in ("record_id", "name_or_title", "date", "category"):
            self.assertContains(
                response, f'<span class="example-target">{STANDARD_TEMPLATE.get_field(key).label}</span>'
            )
        self.assertContains(response, "Kept as an additional column")

    def test_every_supported_type_has_a_label_and_hint(self):
        self.assertEqual(set(FIELD_TYPE_LABELS), set(SUPPORTED_FIELD_TYPES))
        self.assertEqual(set(FIELD_TYPE_HINTS), set(SUPPORTED_FIELD_TYPES))
