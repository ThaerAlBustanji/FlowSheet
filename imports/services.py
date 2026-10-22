import datetime
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from openpyxl import load_workbook

logger = logging.getLogger(__name__)

SAMPLE_ROW_LIMIT = 5

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
MAX_QUERY_LENGTH = 200


class WorkbookAnalysisError(Exception):
    """A workbook could not be analyzed. The message is safe to show to users."""

    def __init__(self, message, code):
        super().__init__(message)
        self.message = message
        self.code = code


class InvalidRowQuery(Exception):
    """A rows request had invalid parameters. The message is safe to show to users."""

    def __init__(self, message, code):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class SheetData:
    """Every non-blank data row of a worksheet, as JSON-ready values.

    `headers` and each row's values have the same length, so positions line up.
    """

    worksheet: str
    headers: list
    rows: list  # [(excel_row_number, [values...]), ...]


# ---- Reading workbooks ------------------------------------------------------


def inspect_workbook(file_obj):
    """Describe the structure of the active worksheet in an .xlsx file.

    The first row is treated as the header row. Fully blank rows are not
    counted, and columns to the right of the last header are ignored.
    """
    return _read_active_sheet(file_obj, _inspect_active_sheet)


def read_sheet(file_obj):
    """Read every non-blank data row of the active worksheet.

    Unlike inspect_workbook, every column through the last used one is kept,
    including columns whose header cell is blank.
    """
    return _read_active_sheet(file_obj, _read_all_rows)


def _read_active_sheet(file_obj, reader):
    """Open a workbook read-only, run `reader` on its active sheet, and close it."""
    try:
        workbook = load_workbook(file_obj, read_only=True, data_only=True)
    except Exception:
        logger.exception("Failed to open workbook")
        raise WorkbookAnalysisError(
            "The file could not be read as an Excel workbook.", code="invalid_workbook"
        )

    try:
        sheet = workbook.active
        if sheet is None or not hasattr(sheet, "iter_rows"):
            raise WorkbookAnalysisError(
                "The workbook has no worksheet to analyze.", code="no_worksheet"
            )
        # Dimensions stored in the file can be missing or wrong; read every row.
        sheet.reset_dimensions()
        return reader(sheet)
    except WorkbookAnalysisError:
        raise
    except Exception:
        logger.exception("Failed to read worksheet")
        raise WorkbookAnalysisError(
            "The worksheet content could not be read.", code="unreadable_content"
        )
    finally:
        workbook.close()


def _split_header(sheet):
    """Return the header row and an iterator of (excel_row_number, row) for non-blank rows."""
    rows = enumerate(sheet.iter_rows(values_only=True), start=1)
    _, header_row = next(rows, (1, ()))
    data_rows = (
        (number, row) for number, row in rows if not all(_is_blank(value) for value in row)
    )
    return header_row, data_rows


def _require_headers(headers, row_count):
    if not headers:
        if row_count:
            raise WorkbookAnalysisError(
                "The first row must contain column headers.", code="missing_headers"
            )
        raise WorkbookAnalysisError("The worksheet is empty.", code="empty_worksheet")


def _inspect_active_sheet(sheet):
    header_row, data_rows = _split_header(sheet)
    headers = _trim_trailing_blanks(header_row)

    row_count = 0
    sample_rows = []
    for _, row in data_rows:
        row_count += 1
        if len(sample_rows) < SAMPLE_ROW_LIMIT:
            sample_rows.append(_fit_to_width(row, len(headers)))

    _require_headers(headers, row_count)

    return {
        "worksheet": sheet.title,
        "headers": [_to_json_value(value) for value in headers],
        "row_count": row_count,
        "sample_rows": sample_rows,
    }


def _read_all_rows(sheet):
    header_row, data_rows = _split_header(sheet)
    headers = _trim_trailing_blanks(header_row)

    rows = []
    width = len(headers)
    for number, row in data_rows:
        values = [_to_json_value(value) for value in _trim_trailing_none(row)]
        width = max(width, len(values))
        rows.append((number, values))

    _require_headers(headers, len(rows))

    for _, values in rows:
        values.extend([None] * (width - len(values)))

    return SheetData(
        worksheet=sheet.title,
        headers=_fit_to_width(headers, width),
        rows=rows,
    )


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _trim_trailing_blanks(row):
    values = list(row)
    while values and _is_blank(values[-1]):
        values.pop()
    return values


def _trim_trailing_none(row):
    end = len(row)
    while end and row[end - 1] is None:
        end -= 1
    return row[:end]


def _fit_to_width(row, width):
    values = list(row[:width]) + [None] * (width - len(row))
    return [_to_json_value(value) for value in values]


def _to_json_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


# ---- Searching, sorting and paging rows ------------------------------------
# These mirror the rules in core/static/core/js/data-table.js.

# Formats produced by _to_json_value for Excel dates and times.
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")
ISO_TIME = re.compile(r"^\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
STRING_KINDS = {"text", "date", "time"}
SORTABLE_TYPES = {"number", "boolean", "date", "time", "text"}
_DIGIT_RUNS = re.compile(r"(\d+)")


def display_text(value):
    """The text the browser shows for a value, as JavaScript's String() would render it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def column_label(header, index):
    return f"Column {index + 1}" if _is_blank(header) else display_text(header)


def _value_kind(value):
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        if ISO_DATE.match(value):
            return "date"
        if ISO_TIME.match(value):
            return "time"
        return "text"
    return "other"


def column_type(rows, index):
    """Return "number", "boolean", "date", "time", "text", "mixed" or "empty"."""
    kind = None
    for _, values in rows:
        value = values[index]
        if _is_blank(value):
            continue
        value_kind = _value_kind(value)
        if kind is None:
            kind = value_kind
        elif value_kind != kind:
            # Mixing text with dates/times is still text; any other mix is unsafe to sort.
            if value_kind in STRING_KINDS and kind in STRING_KINDS:
                kind = "text"
            else:
                return "mixed"
    if kind == "other":
        return "mixed"
    return kind or "empty"


def describe_columns(sheet):
    columns = []
    for index, header in enumerate(sheet.headers):
        type_ = column_type(sheet.rows, index)
        columns.append(
            {
                "index": index,
                "header": header,
                "label": column_label(header, index),
                "type": type_,
                "sortable": type_ in SORTABLE_TYPES,
            }
        )
    return columns


def column_samples(sheet, limit=3):
    """Up to `limit` distinct non-blank values per column, in sheet order, as display text."""
    samples = [[] for _ in sheet.headers]
    columns_left = len(samples)
    for _, values in sheet.rows:
        for index, value in enumerate(values):
            column = samples[index]
            if len(column) >= limit or _is_blank(value):
                continue
            text = display_text(value)
            if text not in column:
                column.append(text)
                if len(column) == limit:
                    columns_left -= 1
        if columns_left == 0:
            break
    return samples


def _text_sort_key(value):
    # Case- and accent-insensitive, with digit runs compared as numbers ("Item 2" < "Item 10").
    text = unicodedata.normalize("NFKD", value)
    text = "".join(char for char in text if not unicodedata.combining(char)).casefold()
    parts = _DIGIT_RUNS.split(text)
    return tuple(
        (0, int(part), "") if position % 2 else (1, 0, part)
        for position, part in enumerate(parts)
        if part
    )


def _sort_key(type_):
    if type_ == "number":
        return float
    if type_ == "text":
        return lambda value: _text_sort_key(str(value))
    # Booleans compare False < True; ISO dates and times sort correctly as strings.
    return lambda value: value


def search_rows(rows, query):
    needle = query.casefold()
    return [
        row for row in rows
        if any(needle in display_text(value).casefold() for value in row[1])
    ]


def sort_rows(rows, index, type_, direction):
    """Stable sort; blank cells always go last, whatever the direction."""
    filled = [row for row in rows if not _is_blank(row[1][index])]
    blank = [row for row in rows if _is_blank(row[1][index])]
    key = _sort_key(type_)
    filled.sort(key=lambda row: key(row[1][index]), reverse=direction == "desc")
    return filled + blank


def query_rows(sheet, *, page=1, page_size=DEFAULT_PAGE_SIZE, query="", sort=None,
               direction="asc"):
    """Search, then sort, then paginate the rows of a sheet."""
    columns = describe_columns(sheet)

    if sort is not None:
        if not 0 <= sort < len(columns):
            raise InvalidRowQuery("The sort column does not exist.", code="invalid_sort")
        if not columns[sort]["sortable"]:
            raise InvalidRowQuery(
                "This column contains mixed or empty values and can't be sorted.",
                code="invalid_sort",
            )

    rows = search_rows(sheet.rows, query) if query else sheet.rows
    if sort is not None:
        rows = sort_rows(rows, sort, columns[sort]["type"], direction)

    num_pages = max(1, math.ceil(len(rows) / page_size))
    if page > num_pages:
        raise InvalidRowQuery(
            f"Page {page} does not exist; there {'is' if num_pages == 1 else 'are'} "
            f"{num_pages} page{'' if num_pages == 1 else 's'}.",
            code="invalid_page",
        )

    start = (page - 1) * page_size
    page_rows = rows[start:start + page_size]
    return {
        "columns": columns,
        "rows": [values for _, values in page_rows],
        "row_numbers": [number for number, _ in page_rows],
        "total_rows": len(sheet.rows),
        "matching_rows": len(rows),
        "page": page,
        "page_size": page_size,
        "num_pages": num_pages,
        "query": query,
        "sort": sort,
        "dir": direction if sort is not None else None,
    }
