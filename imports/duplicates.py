"""Detect uploads whose contents match a workbook that is still stored.

No fingerprints are stored: an upload is compared with the files that exist right
now, so a deleted import (record or file) no longer blocks the same file.
"""

import hashlib
import logging

from .models import ImportJob

logger = logging.getLogger(__name__)


def file_sha256(file_obj):
    """SHA-256 of a file's contents, read in chunks rather than all at once."""
    digest = hashlib.sha256()
    for chunk in file_obj.chunks():
        digest.update(chunk)
    return digest.hexdigest()


def find_duplicate(uploaded_file):
    """The existing ImportJob whose stored file has the same contents, or None.

    Stored files of a different size cannot match, so only same-size files are hashed.
    Records whose file is missing are ignored.
    """
    upload_digest = None
    jobs = ImportJob.objects.exclude(file="").only("id", "original_filename", "file", "created_at")
    for job in jobs:
        storage, name = job.file.storage, job.file.name
        try:
            if storage.size(name) != uploaded_file.size:
                continue
            if upload_digest is None:
                upload_digest = file_sha256(uploaded_file)
            with storage.open(name, "rb") as stored:
                if file_sha256(stored) == upload_digest:
                    return job
        except OSError:
            # The stored file is missing or unreadable; it cannot block a new upload.
            logger.info("Skipped duplicate check for import job %s: stored file unavailable", job.id)
    return None
