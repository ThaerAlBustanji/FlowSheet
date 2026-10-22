"""Pure functions that map worksheet columns onto the standard template.

A mapping assigns template fields to source columns by zero-based index, and
records the header expected at that index as a safety check:

    {"record_id": {"column": 0, "header": "ID"}, "date": {"column": 3, "header": None}}

Fields that are absent from the mapping, or mapped to None, are unmapped. Nothing
here reads or writes files; the source SheetData is never modified.
"""

import dataclasses
import datetime
import re
from dataclasses import dataclass

from openpyxl.utils import get_column_letter

from .services import SheetData, column_label, display_text, query_rows
from .standard_template import RESERVED_KEY_PREFIX, STANDARD_TEMPLATE


@dataclass(frozen=True)
class MappingIssue:
    code: str
    message: str
    field: str = None
    column: int = None
    details: dict = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class ValueIssue:
    """A source value that could not be converted. `value` is the original, unchanged."""

    row_number: int
    field: str
    column: int
    code: str
    message: str
    value: object


@dataclass(frozen=True)
class OutputColumn:
    key: str
    label: str
    kind: str  # "template" or "additional"
    type: str = None  # template field type; None for additional columns
    source_column: int = None  # None when a template field is unmapped
    source_header: object = None


@dataclass(frozen=True)
class TransformResult:
    template_key: str
    template_version: int
    columns: list
    rows: list  # [(excel_row_number, [values...]), ...], same shape as SheetData.rows
    issues: list


class MappingError(Exception):
    def __init__(self, issues):
        super().__init__("; ".join(issue.message for issue in issues))
        self.issues = issues


class ConversionError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---- Mapping validation ------------------------------------------------------


def validate_mapping(mapping, headers, template=STANDARD_TEMPLATE):
    """Return a list of MappingIssue; an empty list means the mapping can be applied."""
    if not isinstance(mapping, dict):
        return [MappingIssue("invalid_mapping", "The mapping must be an object of field assignments.")]

    issues = []
    assigned = {}  # column -> [field keys], in template order

    for key in mapping:
        if template.get_field(key) is None:
            issues.append(MappingIssue("unknown_field", f"'{key}' is not a template field.", field=key))

    for template_field in template.fields:
        reference = mapping.get(template_field.key)
        if reference is None:
            continue
        key = template_field.key

        if not isinstance(reference, dict) or "column" not in reference or "header" not in reference:
            issues.append(MappingIssue(
                "invalid_reference",
                f"'{key}' must reference a source column by 'column' index and 'header'.",
                field=key,
            ))
            continue

        column = reference["column"]
        if isinstance(column, bool) or not isinstance(column, int):
            issues.append(MappingIssue(
                "invalid_reference", f"'{key}' must use a whole-number column index.", field=key
            ))
            continue
        if not 0 <= column < len(headers):
            issues.append(MappingIssue(
                "column_out_of_range",
                f"'{key}' references column index {column}, but the sheet has {len(headers)} columns.",
                field=key,
                column=column,
            ))
            continue
        if not _same_header(reference["header"], headers[column]):
            issues.append(MappingIssue(
                "header_mismatch",
                f"'{key}' expects header {reference['header']!r} at column index {column}, "
                f"but the sheet has {headers[column]!r}.",
                field=key,
                column=column,
                details={"expected": reference["header"], "actual": headers[column]},
            ))
            continue

        assigned.setdefault(column, []).append(key)

    for column, keys in assigned.items():
        if len(keys) > 1:
            issues.append(MappingIssue(
                "duplicate_column",
                f"Column index {column} is assigned to more than one field: {', '.join(keys)}.",
                column=column,
                details={"fields": keys},
            ))

    return issues


def _same_header(expected, actual):
    # Strict: True == 1 and 1 == 1.0 in Python, but they are different headers.
    return type(expected) is type(actual) and expected == actual


# ---- Stored mappings ---------------------------------------------------------


def build_mapping_record(mapping, headers, template=STANDARD_TEMPLATE):
    """The JSON stored on ImportJob.column_mapping for a mapping that passed validate_mapping.

    Every template field is listed, with None for unmapped fields. The source
    headers are kept so a later step can see exactly which columns stay
    additional, and can detect if the record no longer matches the sheet.
    """
    fields = {}
    for template_field in template.fields:
        reference = mapping.get(template_field.key)
        fields[template_field.key] = (
            None if reference is None
            else {"column": reference["column"], "header": reference["header"]}
        )
    return {
        "template": template.key,
        "template_version": template.version,
        "fields": fields,
        "source_headers": list(headers),
    }


def mapping_from_record(record, template=STANDARD_TEMPLATE):
    """The mapping stored in a record, or None if it is missing or for another template version."""
    if (
        not isinstance(record, dict)
        or record.get("template") != template.key
        or record.get("template_version") != template.version
        or not isinstance(record.get("fields"), dict)
    ):
        return None
    return {key: value for key, value in record["fields"].items() if value is not None}


def unmapped_columns(mapping, column_count):
    """Indexes of source columns that no field uses; transform_sheet keeps them as additional columns."""
    used = {
        reference["column"] for reference in mapping.values()
        if isinstance(reference, dict) and isinstance(reference.get("column"), int)
    }
    return [index for index in range(column_count) if index not in used]


# ---- Value conversion --------------------------------------------------------

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The form read_sheet() produces for Excel date cells.
_ISO_DATETIME = re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?$")


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def to_text(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        # Shown exactly as the results page displays the original value.
        return display_text(value)
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    raise ConversionError("incompatible_type", "This value cannot be represented as text.")


def to_date(value):
    """Accept only unambiguous ISO dates, or midnight datetimes from Excel date cells."""
    if _is_blank(value):
        return None
    if isinstance(value, datetime.datetime):
        if value.time() != datetime.time(0, 0):
            raise ConversionError("date_has_time", "The value includes a time of day.")
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if not isinstance(value, str):
        raise ConversionError(
            "incompatible_type", "Only dates can be placed in a date field."
        )

    text = value.strip()
    match = _ISO_DATETIME.match(text)
    date_part = match.group(1) if match else text if _ISO_DATE.match(text) else None
    if date_part is None:
        raise ConversionError(
            "invalid_date",
            "Unrecognized date format. Only Excel date cells and YYYY-MM-DD text are accepted.",
        )
    try:
        parsed = datetime.date.fromisoformat(date_part)
    except ValueError:
        raise ConversionError("invalid_date", "This is not a real calendar date.")
    if match and any(int(part or 0) for part in match.groups()[1:]):
        raise ConversionError("date_has_time", "The value includes a time of day.")
    return parsed.isoformat()


CONVERTERS = {"text": to_text, "date": to_date}


# ---- Transformation ----------------------------------------------------------


def transform_sheet(sheet, mapping, template=STANDARD_TEMPLATE):
    """Map a SheetData onto the template.

    Output columns are the template fields in template order, followed by every
    unmapped source column in source order. Raises MappingError if the mapping
    is invalid. Values that cannot be converted become None and are reported in
    `issues` with their original value.
    """
    if not isinstance(sheet, SheetData):
        raise TypeError("transform_sheet expects a SheetData")

    mapping_issues = validate_mapping(mapping, sheet.headers, template)
    if mapping_issues:
        raise MappingError(mapping_issues)

    columns = []
    sources = []  # (source column index or None, converter or None, template field key or None)
    mapped_columns = set()

    for template_field in template.fields:
        reference = mapping.get(template_field.key)
        source = reference["column"] if reference is not None else None
        if source is not None:
            mapped_columns.add(source)
        columns.append(OutputColumn(
            key=template_field.key,
            label=template_field.label,
            kind="template",
            type=template_field.type,
            source_column=source,
            source_header=sheet.headers[source] if source is not None else None,
        ))
        sources.append((source, CONVERTERS[template_field.type], template_field.key))

    for index, header in enumerate(sheet.headers):
        if index in mapped_columns:
            continue
        columns.append(OutputColumn(
            key=f"{RESERVED_KEY_PREFIX}{index}",
            label=column_label(header, index),
            kind="additional",
            source_column=index,
            source_header=header,
        ))
        sources.append((index, None, None))

    rows = []
    issues = []
    for row_number, values in sheet.rows:
        output = []
        for source, converter, field_key in sources:
            if source is None:
                output.append(None)
                continue
            value = values[source]
            if converter is None:
                output.append(value)  # additional columns keep the original value
                continue
            try:
                output.append(converter(value))
            except ConversionError as exc:
                output.append(None)
                issues.append(ValueIssue(
                    row_number=row_number,
                    field=field_key,
                    column=source,
                    code=exc.code,
                    message=exc.message,
                    value=value,
                ))
        rows.append((row_number, output))

    return TransformResult(
        template_key=template.key,
        template_version=template.version,
        columns=columns,
        rows=rows,
        issues=issues,
    )


# ---- Browsing transformed rows -------------------------------------------------


def query_transformed_rows(result, worksheet, *, only_issues=False, **query):
    """Search, sort and paginate a TransformResult, as query_rows does for a sheet.

    Each column is described as template field or additional column, and the
    conversion issues for the returned rows are included with their original values.
    """
    issue_rows = {issue.row_number for issue in result.issues}
    rows = [row for row in result.rows if row[0] in issue_rows] if only_issues else result.rows
    sheet = SheetData(worksheet=worksheet, headers=[c.label for c in result.columns], rows=rows)
    page = query_rows(sheet, **query)

    for meta, column in zip(page["columns"], result.columns):
        if column.kind == "additional":
            note = f"Additional · {get_column_letter(column.source_column + 1)}"
        elif column.source_column is not None:
            note = f"From {get_column_letter(column.source_column + 1)}"
        else:
            note = "Not mapped"
        meta.update(key=column.key, kind=column.kind, source_column=column.source_column, note=note)

    output_index = {column.key: index for index, column in enumerate(result.columns)}
    issues_by_row = {}
    for issue in result.issues:
        issues_by_row.setdefault(issue.row_number, []).append(issue)
    page_issues = [
        {
            "row": position,
            "column": output_index[issue.field],
            "code": issue.code,
            "message": issue.message,
            "value": issue.value,
        }
        for position, row_number in enumerate(page["row_numbers"])
        for issue in issues_by_row.get(row_number, [])
    ]

    labels = {column.key: column.label for column in result.columns}
    counts = {}
    for issue in result.issues:
        counts[(issue.field, issue.code)] = counts.get((issue.field, issue.code), 0) + 1
    summary = [
        {"field": field, "label": labels[field], "code": code, "count": count}
        for (field, code), count in counts.items()
    ]

    page.update(
        total_rows=len(result.rows),
        only_issues=only_issues,
        issues=page_issues,
        issue_total=len(result.issues),
        issue_rows=len(issue_rows),
        issue_summary=summary,
        template=result.template_key,
        template_version=result.template_version,
    )
    return page
