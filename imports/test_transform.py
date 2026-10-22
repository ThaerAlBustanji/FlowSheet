import datetime
import io
from dataclasses import FrozenInstanceError

from django.test import SimpleTestCase
from openpyxl import Workbook

from .services import SheetData, read_sheet
from .standard_template import (
    STANDARD_TEMPLATE,
    SUPPORTED_FIELD_TYPES,
    Template,
    TemplateField,
)
from .transform import (
    CONVERTERS,
    ConversionError,
    MappingError,
    to_date,
    transform_sheet,
    validate_mapping,
)


def text_field(key, **kwargs):
    return TemplateField(key=key, label=key.title(), type="text", description="d", **kwargs)


def make_sheet(headers, rows, first_row_number=2):
    """Build a SheetData the way read_sheet() does: padded rows with Excel row numbers."""
    width = len(headers)
    return SheetData(
        worksheet="Sheet1",
        headers=list(headers),
        rows=[
            (first_row_number + offset, list(values) + [None] * (width - len(values)))
            for offset, values in enumerate(rows)
        ],
    )


def ref(column, header):
    return {"column": column, "header": header}


class StandardTemplateTests(SimpleTestCase):
    def test_fields_keys_labels_and_types(self):
        self.assertEqual(
            [(f.key, f.label, f.type, f.required) for f in STANDARD_TEMPLATE.fields],
            [
                ("record_id", "Identifier", "text", False),
                ("name_or_title", "Name or Title", "text", False),
                ("date", "Date", "date", False),
                ("category", "Category", "text", False),
                ("description", "Description", "text", False),
            ],
        )
        self.assertEqual((STANDARD_TEMPLATE.key, STANDARD_TEMPLATE.version), ("standard", 1))

    def test_every_field_has_description_and_lowercase_aliases(self):
        for template_field in STANDARD_TEMPLATE.fields:
            with self.subTest(field=template_field.key):
                self.assertTrue(template_field.description)
                self.assertTrue(template_field.aliases)
                self.assertTrue(all(alias == alias.lower() for alias in template_field.aliases))

    def test_every_supported_type_has_a_converter(self):
        self.assertEqual(set(CONVERTERS), set(SUPPORTED_FIELD_TYPES))

    def test_template_is_immutable(self):
        with self.assertRaises(FrozenInstanceError):
            STANDARD_TEMPLATE.version = 2

    def test_invalid_definitions_are_rejected(self):
        invalid = {
            "bad key": lambda: text_field("Record ID"),
            "reserved prefix": lambda: text_field("source_1"),
            "unsupported type": lambda: TemplateField(key="x", label="X", type="money", description="d"),
            "blank label": lambda: TemplateField(key="x", label=" ", type="text", description="d"),
            "duplicate keys": lambda: Template(key="t", version=1, fields=(text_field("a"), text_field("a"))),
            "no fields": lambda: Template(key="t", version=1, fields=()),
            "bad version": lambda: Template(key="t", version=0, fields=(text_field("a"),)),
        }
        for name, build in invalid.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    build()


class ValidateMappingTests(SimpleTestCase):
    headers = ["ID", None, "Name", "Name", "When"]

    def codes(self, mapping):
        return [issue.code for issue in validate_mapping(mapping, self.headers)]

    def test_valid_mapping_with_duplicate_and_blank_headers(self):
        mapping = {
            "record_id": ref(0, "ID"),
            "name_or_title": ref(3, "Name"),  # the second of two "Name" columns
            "description": ref(1, None),  # blank header, referenced by index
        }

        self.assertEqual(validate_mapping(mapping, self.headers), [])

    def test_empty_mapping_is_valid(self):
        self.assertEqual(validate_mapping({}, self.headers), [])
        self.assertEqual(validate_mapping({"date": None}, self.headers), [])

    def test_header_name_alone_is_not_accepted(self):
        self.assertEqual(self.codes({"record_id": "ID"}), ["invalid_reference"])
        self.assertEqual(self.codes({"record_id": {"header": "ID"}}), ["invalid_reference"])
        self.assertEqual(self.codes({"record_id": {"column": 0}}), ["invalid_reference"])

    def test_invalid_column_indexes(self):
        cases = {"negative": -1, "too large": 5, "string": "0", "float": 0.0, "bool": True}
        for name, column in cases.items():
            with self.subTest(name):
                codes = self.codes({"record_id": {"column": column, "header": "ID"}})
                self.assertIn(codes, (["column_out_of_range"], ["invalid_reference"]))

    def test_header_mismatch(self):
        issues = validate_mapping({"name_or_title": ref(2, "Title")}, self.headers)

        self.assertEqual([i.code for i in issues], ["header_mismatch"])
        self.assertEqual(issues[0].details, {"expected": "Title", "actual": "Name"})

    def test_header_comparison_is_strict_about_type(self):
        issues = validate_mapping({"record_id": ref(0, 1)}, [True])

        self.assertEqual([i.code for i in issues], ["header_mismatch"])

    def test_one_column_assigned_to_multiple_fields(self):
        issues = validate_mapping(
            {"name_or_title": ref(2, "Name"), "category": ref(2, "Name")}, self.headers
        )

        self.assertEqual([i.code for i in issues], ["duplicate_column"])
        self.assertEqual(issues[0].details, {"fields": ["name_or_title", "category"]})

    def test_unknown_field_and_non_object_mapping(self):
        self.assertEqual(self.codes({"amount": ref(0, "ID")}), ["unknown_field"])
        self.assertEqual(self.codes(["record_id"]), ["invalid_mapping"])

    def test_transform_refuses_invalid_mapping(self):
        sheet = make_sheet(self.headers, [["1"]])

        with self.assertRaises(MappingError) as ctx:
            transform_sheet(sheet, {"record_id": ref(9, "ID")})

        self.assertEqual([i.code for i in ctx.exception.issues], ["column_out_of_range"])


class TransformSheetTests(SimpleTestCase):
    def test_maps_fields_preserves_additional_columns_and_row_numbers(self):
        sheet = make_sheet(
            ["Code", "Title", "Amount", None, "Notes"],
            [
                ["A-1", "First", 10, "x", "note 1"],
                ["A-2", "Second", 20.5, None, None],
            ],
            first_row_number=3,
        )
        original_rows = [(n, list(v)) for n, v in sheet.rows]

        result = transform_sheet(sheet, {
            "record_id": ref(0, "Code"),
            "name_or_title": ref(1, "Title"),
            "description": ref(4, "Notes"),
        })

        self.assertEqual(
            [(c.key, c.label, c.kind, c.source_column) for c in result.columns],
            [
                ("record_id", "Identifier", "template", 0),
                ("name_or_title", "Name or Title", "template", 1),
                ("date", "Date", "template", None),
                ("category", "Category", "template", None),
                ("description", "Description", "template", 4),
                ("source_2", "Amount", "additional", 2),
                ("source_3", "Column 4", "additional", 3),
            ],
        )
        self.assertEqual(result.rows, [
            (3, ["A-1", "First", None, None, "note 1", 10, "x"]),
            (4, ["A-2", "Second", None, None, None, 20.5, None]),
        ])
        self.assertEqual(result.issues, [])
        self.assertEqual((result.template_key, result.template_version), ("standard", 1))
        # The source data is untouched.
        self.assertEqual([(n, v) for n, v in sheet.rows], original_rows)

    def test_empty_mapping_keeps_every_source_column(self):
        sheet = make_sheet(["A", "B"], [[1, 2]])

        result = transform_sheet(sheet, {})

        self.assertEqual(result.rows, [(2, [None, None, None, None, None, 1, 2])])
        self.assertEqual([c.source_header for c in result.columns[5:]], ["A", "B"])

    def test_additional_column_values_are_not_converted(self):
        value = "2026-01-02T00:00:00"
        sheet = make_sheet(["When", "Flag"], [[value, True]])

        result = transform_sheet(sheet, {})

        self.assertEqual(result.rows[0][1][5:], [value, True])

    def test_numbers_and_booleans_become_their_displayed_text(self):
        sheet = make_sheet(["ID", "Name", "Kind"], [[1001, 2.0, True], [3.5, "x", False]])

        result = transform_sheet(sheet, {
            "record_id": ref(0, "ID"), "name_or_title": ref(1, "Name"), "category": ref(2, "Kind"),
        })

        self.assertEqual([row[1][:4] for row in result.rows], [
            ["1001", "2", None, "true"],
            ["3.5", "x", None, "false"],
        ])

    def test_dates_convert_strictly(self):
        values = [
            "2026-01-02T00:00:00",  # an Excel date cell, as read_sheet() returns it
            "2026-01-03",           # ISO date typed as text
            "  ",                   # blank: null without an issue
            "01/02/2026",           # ambiguous day/month order
            "2 Jan 2026",
            "2026-02-30",           # not a real date
            "2026-01-02T09:30:00",  # has a time of day
            45000,                  # a number, e.g. an unformatted Excel date serial
            True,
        ]
        sheet = make_sheet(["When"], [[value] for value in values])

        result = transform_sheet(sheet, {"date": ref(0, "When")})

        self.assertEqual(
            [values[2] for _, values in result.rows],
            ["2026-01-02", "2026-01-03", None, None, None, None, None, None, None],
        )
        self.assertEqual(
            [(i.row_number, i.code, i.value) for i in result.issues],
            [
                (5, "invalid_date", "01/02/2026"),
                (6, "invalid_date", "2 Jan 2026"),
                (7, "invalid_date", "2026-02-30"),
                (8, "date_has_time", "2026-01-02T09:30:00"),
                (9, "incompatible_type", 45000),
                (10, "incompatible_type", True),
            ],
        )
        self.assertTrue(all(i.field == "date" and i.column == 0 for i in result.issues))

    def test_incompatible_text_value_is_reported_with_original(self):
        marker = object()
        sheet = make_sheet(["ID"], [[marker]])

        result = transform_sheet(sheet, {"record_id": ref(0, "ID")})

        self.assertEqual(result.rows, [(2, [None, None, None, None, None])])
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0].code, "incompatible_type")
        self.assertIs(result.issues[0].value, marker)

    def test_to_date_accepts_date_objects(self):
        self.assertEqual(to_date(datetime.date(2026, 5, 1)), "2026-05-01")
        self.assertEqual(to_date(datetime.datetime(2026, 5, 1)), "2026-05-01")
        with self.assertRaises(ConversionError):
            to_date(datetime.datetime(2026, 5, 1, 8, 0))

    def test_end_to_end_with_a_real_workbook(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Ref", None, "Ref", "Placed"])
        sheet.append(["R1", "extra", "dup", datetime.date(2026, 3, 4)])
        sheet.append([None, None, None, None])
        sheet.append(["R2", None, "dup2", "03/04/2026"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)

        result = transform_sheet(read_sheet(buffer), {
            "record_id": ref(2, "Ref"),  # the second "Ref" column
            "date": ref(3, "Placed"),
        })

        self.assertEqual(result.rows, [
            (2, ["dup", None, "2026-03-04", None, None, "R1", "extra"]),
            (4, ["dup2", None, None, None, None, "R2", None]),
        ])
        self.assertEqual(
            [(i.row_number, i.code, i.value) for i in result.issues],
            [(4, "invalid_date", "03/04/2026")],
        )
