import io
import shutil
import tempfile
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from . import duplicates
from .models import ImportJob

TEMP_MEDIA_ROOT = tempfile.mkdtemp()


def workbook_bytes(*values):
    workbook = Workbook()
    workbook.active.append(["Name"])
    for value in values:
        workbook.active.append([value])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class DuplicateUploadTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def upload(self, name, content):
        return self.client.post(reverse("imports:upload"), {"file": SimpleUploadedFile(name, content)})

    def test_same_contents_with_a_different_name_is_rejected(self):
        content = workbook_bytes("Alice")
        first = self.upload("staff.xlsx", content)

        second = self.upload("renamed copy.xlsx", content)

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["code"], "duplicate_file")
        self.assertIn("already been uploaded as “staff.xlsx”", second.json()["error"])
        self.assertEqual(ImportJob.objects.count(), 1)

    def test_different_contents_with_the_same_name_are_allowed(self):
        first = self.upload("report.xlsx", workbook_bytes("Alice"))
        second = self.upload("report.xlsx", workbook_bytes("Bob"))

        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(ImportJob.objects.count(), 2)

    def test_same_size_but_different_contents_are_allowed(self):
        first_content = workbook_bytes("Alice")
        second_content = bytearray(first_content)
        second_content[-30] ^= 0xFF  # same length and ZIP signature, different bytes
        self.assertEqual(len(first_content), len(second_content))
        self.upload("a.xlsx", first_content)

        response = self.upload("b.xlsx", bytes(second_content))

        self.assertEqual(response.status_code, 201)

    def test_reupload_is_allowed_after_the_previous_import_is_deleted(self):
        content = workbook_bytes("Alice")
        job_id = self.upload("staff.xlsx", content).json()["id"]
        job = ImportJob.objects.get(id=job_id)
        job.file.delete(save=False)
        job.delete()

        response = self.upload("staff.xlsx", content)

        self.assertEqual(response.status_code, 201)

    def test_reupload_is_allowed_when_the_previous_file_is_missing(self):
        content = workbook_bytes("Alice")
        job = ImportJob.objects.get(id=self.upload("staff.xlsx", content).json()["id"])
        job.file.storage.delete(job.file.name)  # record kept, stored file gone

        with self.assertLogs("imports.duplicates", "INFO"):
            response = self.upload("staff.xlsx", content)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(ImportJob.objects.count(), 2)

    def test_only_same_size_files_are_hashed(self):
        self.upload("small.xlsx", workbook_bytes("A"))
        self.upload("large.xlsx", workbook_bytes(*[f"Person {i}" for i in range(200)]))

        with mock.patch.object(duplicates, "file_sha256", wraps=duplicates.file_sha256) as hasher:
            self.upload("other.xlsx", workbook_bytes("B"))

        # The upload and the one same-size stored file are hashed; the larger file is skipped.
        self.assertLessEqual(hasher.call_count, 2)

    def test_existing_validation_still_runs_first(self):
        response = self.upload("notes.txt", workbook_bytes("Alice"))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "invalid_extension")
