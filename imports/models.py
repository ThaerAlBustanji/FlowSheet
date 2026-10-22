import uuid

from django.db import models


def import_upload_path(instance, filename):
    """Build the storage path from the job UUID; the client filename is never used."""
    return f"imports/{instance.id}.xlsx"


class ImportStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PROCESSING = "processing", "Processing"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


class ImportJob(models.Model):
    """Tracks a single uploaded file through the processing workflow."""

    Status = ImportStatus

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    original_filename = models.CharField(max_length=255)
    file = models.FileField(upload_to=import_upload_path, max_length=255)
    status = models.CharField(
        max_length=20,
        choices=ImportStatus.choices,
        default=ImportStatus.PENDING,
        db_index=True,
    )
    error_message = models.TextField(blank=True, default="")
    # The user's saved mapping onto the standard template; see transform.build_mapping_record.
    column_mapping = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ImportStatus.values),
                name="importjob_status_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(original_filename=""),
                name="importjob_original_filename_not_empty",
            ),
        ]

    def __str__(self):
        return f"{self.original_filename} ({self.status})"
