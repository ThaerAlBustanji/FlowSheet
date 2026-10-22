import json
import logging
import re
import uuid

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from openpyxl.utils import get_column_letter

from core import grok

from .ai_mapping import (
    AISuggestionError,
    clean_suggestions,
    request_suggestions,
    suggestions_as_mapping,
    suggestions_to_json,
)
from .duplicates import find_duplicate
from .models import ImportJob
from .standard_template import STANDARD_TEMPLATE
from .services import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MAX_QUERY_LENGTH,
    InvalidRowQuery,
    WorkbookAnalysisError,
    column_label,
    column_samples,
    describe_columns,
    inspect_workbook,
    query_rows,
    read_sheet,
)
from .transform import (
    MappingError,
    MappingIssue,
    build_mapping_record,
    query_transformed_rows,
    transform_sheet,
    mapping_from_record,
    unmapped_columns,
    validate_mapping,
)
from .validators import validate_excel_upload

logger = logging.getLogger(__name__)

# Analysis errors that mean the stored file can never be processed.
JOB_FAILING_ANALYSIS_CODES = {"invalid_workbook", "unreadable_content"}


@require_POST
def upload(request):
    uploaded_file = request.FILES.get("file")
    if uploaded_file is None:
        return JsonResponse(
            {"error": "No file was uploaded. Send it in the 'file' field.", "code": "missing_file"},
            status=400,
        )

    try:
        validate_excel_upload(uploaded_file)
    except ValidationError as exc:
        status = 413 if exc.code == "too_large" else 400
        return JsonResponse({"error": exc.messages[0], "code": exc.code}, status=status)

    # Same contents as a workbook that is still stored, whatever the filename.
    duplicate = find_duplicate(uploaded_file)
    if duplicate is not None:
        return JsonResponse(
            {
                "error": (
                    f"This file has already been uploaded as “{duplicate.original_filename}”. "
                    "Open it from Recent imports instead of uploading it again."
                ),
                "code": "duplicate_file",
            },
            status=409,
        )

    job = ImportJob.objects.create(
        original_filename=uploaded_file.name,
        file=uploaded_file,
    )
    return JsonResponse(
        {
            "id": str(job.id),
            "original_filename": job.original_filename,
            "status": job.status,
        },
        status=201,
    )


@require_GET
def analyze(request, job_id):
    job = get_object_or_404(ImportJob, id=job_id)

    if job.status != ImportJob.Status.PENDING:
        return JsonResponse(
            {"error": "Only pending import jobs can be analyzed.", "code": "job_not_pending"},
            status=409,
        )
    if not job.file:
        return JsonResponse(
            {"error": "This import job has no stored file.", "code": "no_file"},
            status=409,
        )

    structure, error_response = _read_job_file(job, inspect_workbook)
    if error_response:
        return error_response

    return JsonResponse({"id": str(job.id), **structure})


@require_GET
def standard_template(request):
    # The types the template uses, in order of first appearance.
    field_types = {}
    for field in STANDARD_TEMPLATE.fields:
        field_types.setdefault(field.type, (field.type, field.type_label, field.type_hint))

    # "Start Mapping" goes to a workbook's mapping page when the page was opened for one
    # (e.g. from that mapping page via ?job=<id>); otherwise to the dashboard to pick a file.
    context_job = _mappable_job(request.GET.get("job", ""))
    start_mapping_url = (
        reverse("imports:mapping", args=[context_job.id]) if context_job else reverse("core:dashboard")
    )

    example = [
        {"source": source, "field": STANDARD_TEMPLATE.get_field(key)}
        for source, key in TEMPLATE_EXAMPLE
    ]
    return render(
        request,
        "imports/standard_template.html",
        {
            "standard_template": STANDARD_TEMPLATE,
            "field_types": list(field_types.values()),
            "example": example,
            "example_additional": TEMPLATE_EXAMPLE_ADDITIONAL,
            "context_job": context_job,
            "start_mapping_url": start_mapping_url,
        },
    )


# Illustrative source headers for the template page's example (an employee list).
TEMPLATE_EXAMPLE = [
    ("Employee No.", "record_id"),
    ("Full Name", "name_or_title"),
    ("Hire Date", "date"),
    ("Department", "category"),
]
TEMPLATE_EXAMPLE_ADDITIONAL = "Salary"


def _mappable_job(raw_id):
    """The import job for a ?job= value, if it exists and can be mapped; otherwise None."""
    try:
        job_id = uuid.UUID(str(raw_id))
    except ValueError:
        return None
    job = ImportJob.objects.filter(id=job_id).only("id", "original_filename", "status", "file").first()
    if job is None or job.status == ImportJob.Status.FAILED or not job.file:
        return None
    return job


@require_GET
def results(request, job_id):
    job = get_object_or_404(ImportJob, id=job_id)
    return render(
        request,
        "imports/results.html",
        {"job": job, "is_failed": job.status == ImportJob.Status.FAILED},
    )


@require_GET
def rows(request, job_id):
    job = get_object_or_404(ImportJob, id=job_id)

    if job.status == ImportJob.Status.FAILED:
        return JsonResponse(
            {"error": job.error_message or "This import failed.", "code": "job_failed"},
            status=409,
        )
    if not job.file:
        return JsonResponse(
            {"error": "This import job has no stored file.", "code": "no_file"},
            status=409,
        )

    try:
        params = _parse_rows_params(request.GET)
    except InvalidRowQuery as exc:
        return JsonResponse({"error": exc.message, "code": exc.code}, status=400)

    sheet, error_response = _read_job_file(job, read_sheet)
    if error_response:
        return error_response

    try:
        result = query_rows(sheet, **params)
    except InvalidRowQuery as exc:
        return JsonResponse({"error": exc.message, "code": exc.code}, status=400)

    return JsonResponse({"id": str(job.id), "worksheet": sheet.worksheet, **result})


@require_GET
def standardized(request, job_id):
    """Page shell for the transformed data; rows are loaded from standardized_rows."""
    job = get_object_or_404(ImportJob, id=job_id)
    record = job.column_mapping or {}
    saved = mapping_from_record(job.column_mapping)
    source_headers = record.get("source_headers") if isinstance(record.get("source_headers"), list) else []

    mapped_fields = []
    for field in STANDARD_TEMPLATE.fields:
        reference = (saved or {}).get(field.key)
        column = reference.get("column") if isinstance(reference, dict) else None
        mapped_fields.append({
            "field": field,
            "letter": get_column_letter(column + 1) if isinstance(column, int) else None,
            "label": column_label(reference.get("header"), column) if isinstance(column, int) else None,
        })
    mapped_count = sum(1 for item in mapped_fields if item["letter"])

    return render(request, "imports/standardized.html", {
        "job": job,
        "is_failed": job.status == ImportJob.Status.FAILED,
        "has_mapping": saved is not None,
        "mapped_fields": mapped_fields,
        "mapped_count": mapped_count,
        "additional_count": max(len(source_headers) - mapped_count, 0),
        "standard_template": STANDARD_TEMPLATE,
    })


@require_GET
def standardized_rows(request, job_id):
    job = get_object_or_404(ImportJob, id=job_id)
    try:
        params = _parse_rows_params(request.GET)
    except InvalidRowQuery as exc:
        return JsonResponse({"error": exc.message, "code": exc.code}, status=400)
    only_issues = request.GET.get("issues", "").strip().lower() in ("1", "true")

    try:
        sheet, result = _load_transformed(job)
        data = query_transformed_rows(result, sheet.worksheet, only_issues=only_issues, **params)
    except JobFileError as exc:
        return JsonResponse({"error": exc.message, "code": exc.code}, status=exc.status)
    except InvalidRowQuery as exc:
        return JsonResponse({"error": exc.message, "code": exc.code}, status=400)

    return JsonResponse({"id": str(job.id), "worksheet": sheet.worksheet, **data})


def _load_transformed(job):
    """Read the job's workbook and apply its saved mapping, raising JobFileError on failure.

    The workbook itself is only read; the transformation happens in memory.
    """
    if job.status == ImportJob.Status.FAILED:
        raise JobFileError(job.error_message or "This import failed.", "job_failed", 409)
    if not job.file:
        raise JobFileError("This import job has no stored file.", "no_file", 409)
    saved = mapping_from_record(job.column_mapping)
    if saved is None:
        raise JobFileError(
            "No mapping has been saved for this workbook yet. Map the columns first.",
            "no_mapping", 409,
        )
    sheet = _load_job_file(job, read_sheet)
    try:
        return sheet, transform_sheet(sheet, saved)
    except MappingError:
        raise JobFileError(
            "The saved mapping no longer matches this workbook. Review the mapping and save it again.",
            "stale_mapping", 409,
        )


MAPPING_FIELD_PREFIX = "field_"
MAPPING_ACTIONS = ("save", "suggest", "apply")
STALE_FORM_MESSAGE = "This form is out of date. Reload the page and choose the columns again."


@require_http_methods(["GET", "POST"])
def mapping(request, job_id):
    job = get_object_or_404(ImportJob, id=job_id)
    context = {"job": job, "standard_template": STANDARD_TEMPLATE}
    error_status = 409 if request.method == "POST" else 200

    if job.status == ImportJob.Status.FAILED:
        context["page_error"] = job.error_message or "This import failed."
        return render(request, "imports/mapping.html", context, status=error_status)
    if not job.file:
        context["page_error"] = "This import job has no stored file."
        return render(request, "imports/mapping.html", context, status=error_status)

    try:
        sheet = _load_job_file(job, read_sheet)
    except JobFileError as exc:
        context["page_error"] = exc.message
        return render(request, "imports/mapping.html", context, status=error_status)

    saved = mapping_from_record(job.column_mapping)
    # A saved mapping for another template version, or one that no longer fits the sheet,
    # is not pre-filled; the user is asked to review it again.
    if job.column_mapping is not None and (saved is None or validate_mapping(saved, sheet.headers)):
        context["stale_mapping"] = True
        saved = None

    issues = []
    suggestions = None
    status = 200
    if request.method == "GET":
        selected = saved or {}
    else:
        action = request.POST.get("action", "save")
        if action not in MAPPING_ACTIONS:
            return HttpResponseBadRequest("Unknown action.")
        selected, form_issues = _mapping_from_form(request.POST)

        if action == "save":
            issues = form_issues or validate_mapping(selected, sheet.headers)
            if not issues:
                job.column_mapping = build_mapping_record(selected, sheet.headers)
                job.save(update_fields=["column_mapping", "updated_at"])
                messages.success(
                    request,
                    "Mapping saved. Standardized data has not been generated yet; "
                    "that happens in a later step.",
                )
                return redirect("imports:mapping", job_id=job.id)
            status = 400

        elif action == "suggest":
            # The only place Grok is called. The user's current selections are kept as they are.
            try:
                suggestions = request_suggestions(sheet)
            except (AISuggestionError, grok.GrokError) as exc:
                context["ai_error"] = exc.message
                status = 503 if getattr(exc, "code", "") == "ai_not_configured" else 502
            else:
                context["ai_message"] = (
                    "AI suggestions are ready. Nothing has been changed or saved; "
                    "review them below and apply them to the form if they look right."
                )

        else:  # apply: the suggestions come back from the browser, so check them again
            try:
                raw = json.loads(request.POST.get("ai_suggestions", ""))
            except ValueError:
                raw = None
            try:
                suggestions = clean_suggestions(raw, sheet.headers)
            except AISuggestionError as exc:
                context["ai_error"] = exc.message
                status = 400
            else:
                selected = _apply_suggestions(selected, suggestions, sheet.headers)
                applied = sum(1 for s in suggestions if s.column is not None)
                context["ai_message"] = (
                    f"Applied {applied} suggestion{'' if applied == 1 else 's'} to the form. "
                    "They are not saved until you click Save mapping."
                )

    context.update(_mapping_context(sheet, selected, issues, saved=saved, suggestions=suggestions))
    return render(request, "imports/mapping.html", context, status=status)


def _apply_suggestions(selected, suggestions, headers):
    """Put usable suggestions into the form selections.

    Fields without a suggestion keep their current selection; a field whose column
    is taken by a suggestion for another field is cleared, so no column is used twice.
    """
    result = {
        key: reference for key, reference in selected.items()
        if isinstance(reference, dict) and isinstance(reference.get("column"), int)
    }
    for key, reference in suggestions_as_mapping(suggestions, headers).items():
        for other in [k for k, r in result.items() if r["column"] == reference["column"] and k != key]:
            del result[other]
        result[key] = reference
    return result


def _mapping_from_form(post):
    """Build a mapping from the submitted form, using the headers the form was rendered with.

    Validation against the workbook's actual headers then catches stale forms.
    """
    try:
        form_headers = json.loads(post.get("source_headers", ""))
    except ValueError:
        form_headers = None
    if not isinstance(form_headers, list):
        return {}, [MappingIssue("stale_form", STALE_FORM_MESSAGE)]

    mapping = {}
    for template_field in STANDARD_TEMPLATE.fields:
        raw = post.get(MAPPING_FIELD_PREFIX + template_field.key, "").strip()
        if not raw:
            continue  # "Not mapped"
        # Anything that isn't a plain non-negative number is left as-is for the validator to reject.
        column = int(raw) if re.fullmatch(r"[0-9]{1,6}", raw) else raw
        header = form_headers[column] if isinstance(column, int) and column < len(form_headers) else None
        mapping[template_field.key] = {"column": column, "header": header}
    return mapping, []


def _mapping_context(sheet, selected, issues, saved=None, suggestions=None):
    columns = describe_columns(sheet)
    samples = column_samples(sheet)
    field_labels = {field.key: field.label for field in STANDARD_TEMPLATE.fields}

    mapped_to = {}
    for key, reference in selected.items():
        column = reference.get("column") if isinstance(reference, dict) else None
        if isinstance(column, int) and 0 <= column < len(columns):
            mapped_to.setdefault(column, []).append(field_labels.get(key, key))

    field_errors = {}
    for issue in issues:
        keys = issue.details.get("fields", []) if issue.code == "duplicate_column" else [issue.field]
        for key in keys:
            if key:
                field_errors.setdefault(key, []).append(issue.message)

    source_columns = [
        {
            **column,
            "letter": get_column_letter(column["index"] + 1),
            "samples": samples[column["index"]],
            "mapped_to": mapped_to.get(column["index"], []),
        }
        for column in columns
    ]
    def column_at(reference):
        column = reference.get("column") if isinstance(reference, dict) else None
        if isinstance(column, int) and 0 <= column < len(source_columns):
            return source_columns[column]
        return None

    field_rows = []
    for template_field in STANDARD_TEMPLATE.fields:
        selected_column = column_at(selected.get(template_field.key))
        field_rows.append({
            "field": template_field,
            "selected": selected_column["index"] if selected_column else None,
            "selected_column": selected_column,
            "saved_column": column_at((saved or {}).get(template_field.key)),
            "errors": field_errors.get(template_field.key, []),
        })

    ai_rows = None
    if suggestions is not None:
        ai_rows = [
            {
                "suggestion": suggestion,
                "field": row["field"],
                "column": source_columns[suggestion.column] if suggestion.column is not None else None,
                "saved_column": row["saved_column"],
            }
            for suggestion, row in zip(suggestions, field_rows)
        ]

    additional = unmapped_columns(selected, len(columns))
    return {
        "has_saved_mapping": saved is not None,
        "ai_configured": grok.is_configured(),
        "ai_rows": ai_rows,
        "ai_has_usable": bool(ai_rows) and any(r["column"] for r in ai_rows),
        "ai_suggestions_json": (
            suggestions_to_json(suggestions, sheet.headers) if suggestions is not None else ""
        ),
        "worksheet": sheet.worksheet,
        "row_count": len(sheet.rows),
        "source_columns": source_columns,
        "field_rows": field_rows,
        "additional_columns": [source_columns[index] for index in additional],
        "issues": issues,
        "source_headers_json": json.dumps(sheet.headers),
        "column_preview": [
            {"index": c["index"], "label": c["label"], "type": c["type"], "samples": c["samples"]}
            for c in source_columns
        ],
    }


class JobFileError(Exception):
    """The job's stored file could not be read. The message is safe to show to users."""

    def __init__(self, message, code, status):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _load_job_file(job, reader):
    """Run `reader` on the job's stored file, raising JobFileError on failure.

    Marks the job failed when its file can never be processed.
    """
    try:
        with job.file.open("rb") as file_obj:
            return reader(file_obj)
    except FileNotFoundError:
        logger.exception("Stored file missing for import job %s", job.id)
        message = "The stored file for this import job is missing."
        _mark_failed(job, message)
        raise JobFileError(message, "file_missing", 409)
    except WorkbookAnalysisError as exc:
        if exc.code in JOB_FAILING_ANALYSIS_CODES:
            _mark_failed(job, exc.message)
        raise JobFileError(exc.message, exc.code, 422)


def _read_job_file(job, reader):
    """Run `reader` on the job's stored file.

    Returns (result, None) on success or (None, error JsonResponse) on failure.
    """
    try:
        return _load_job_file(job, reader), None
    except JobFileError as exc:
        return None, JsonResponse({"error": exc.message, "code": exc.code}, status=exc.status)


def _parse_int(params, name, default, minimum, code, message):
    raw = params.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise InvalidRowQuery(message, code=code)
    if value < minimum:
        raise InvalidRowQuery(message, code=code)
    return value


def _parse_rows_params(params):
    page = _parse_int(
        params, "page", 1, 1, "invalid_page", "The page must be a whole number of 1 or more."
    )
    page_size = _parse_int(
        params, "page_size", DEFAULT_PAGE_SIZE, 1, "invalid_page_size",
        "The page size must be a whole number of 1 or more.",
    )
    sort = _parse_int(
        params, "sort", None, 0, "invalid_sort", "The sort column must be a column number."
    )

    direction = params.get("dir", "").strip().lower() or "asc"
    if direction not in ("asc", "desc"):
        raise InvalidRowQuery("The sort direction must be 'asc' or 'desc'.", code="invalid_sort")

    query = params.get("q", "").strip()
    if len(query) > MAX_QUERY_LENGTH:
        raise InvalidRowQuery(
            f"The search text can be at most {MAX_QUERY_LENGTH} characters.", code="invalid_query"
        )

    return {
        "page": page,
        "page_size": min(page_size, MAX_PAGE_SIZE),
        "query": query,
        "sort": sort,
        "direction": direction,
    }


def _mark_failed(job, message):
    job.status = ImportJob.Status.FAILED
    job.error_message = message
    job.save(update_fields=["status", "error_message", "updated_at"])
