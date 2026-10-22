import os

from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EXTENSIONS = {".xlsx"}

# .xlsx files are ZIP archives, which always start with this local file header.
XLSX_SIGNATURE = b"PK\x03\x04"


def validate_excel_upload(uploaded_file):
    """Validate an uploaded Excel file, raising ValidationError with a specific code."""
    if uploaded_file.size == 0:
        raise ValidationError("The uploaded file is empty.", code="empty")

    max_size = settings.IMPORT_MAX_UPLOAD_SIZE
    if uploaded_file.size > max_size:
        raise ValidationError(
            f"The uploaded file exceeds the {max_size // (1024 * 1024)} MB limit.",
            code="too_large",
        )

    extension = os.path.splitext(uploaded_file.name)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ValidationError("Only .xlsx files are accepted.", code="invalid_extension")

    validate_excel_content(uploaded_file)


def validate_excel_content(uploaded_file):
    """Check the file content looks like an .xlsx file.

    Currently a file-signature check; deeper structural validation belongs here.
    """
    uploaded_file.seek(0)
    header = uploaded_file.read(len(XLSX_SIGNATURE))
    uploaded_file.seek(0)
    if header != XLSX_SIGNATURE:
        raise ValidationError(
            "The file content is not a valid .xlsx file.", code="invalid_content"
        )
