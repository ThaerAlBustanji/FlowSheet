from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render

from imports.models import ImportJob

RECENT_IMPORT_LIMIT = 8

# How each job status is shown in Recent imports: (label, CSS modifier).
RECENT_STATUS_DISPLAY = {
    ImportJob.Status.PENDING: ("Uploaded", "uploaded"),
    ImportJob.Status.PROCESSING: ("Processing", "processing"),
    ImportJob.Status.COMPLETED: ("Completed", "completed"),
    ImportJob.Status.FAILED: ("Failed", "failed"),
}


def health(request):
    return JsonResponse({"status": "ok"})


def dashboard(request):
    # Metadata only: the workbooks themselves are not opened here.
    jobs = ImportJob.objects.only("id", "original_filename", "status", "created_at")[
        :RECENT_IMPORT_LIMIT
    ]
    recent_imports = [
        {
            "job": job,
            "status_label": RECENT_STATUS_DISPLAY[job.status][0],
            "status_class": RECENT_STATUS_DISPLAY[job.status][1],
            "can_view": job.status != ImportJob.Status.FAILED,
        }
        for job in jobs
    ]
    return render(
        request,
        "core/dashboard.html",
        {
            "max_upload_size": settings.IMPORT_MAX_UPLOAD_SIZE,
            "recent_imports": recent_imports,
            "recent_import_limit": RECENT_IMPORT_LIMIT,
        },
    )
