"""
Private document storage and secure upload validation helpers for organizations.

Security rules:
- Uploaded files are stored outside static/public media directories (`private_media/`).
- No public URL serves these files; only authorized super-admin views stream them.
- Filenames are replaced with random UUIDs to prevent collisions and path traversal.
- File extension, declared MIME type, file size (<= 5 MB), and magic bytes are checked.
"""

import os
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

MAX_DOCUMENT_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

ALLOWED_DOCUMENT_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png'}

ALLOWED_CONTENT_TYPES_BY_EXT = {
    '.pdf': {'application/pdf', 'application/x-pdf'},
    '.jpg': {'image/jpeg', 'image/pjpeg'},
    '.jpeg': {'image/jpeg', 'image/pjpeg'},
    '.png': {'image/png'},
}

MAGIC_BYTES_BY_EXT = {
    '.pdf': (b'%PDF-',),
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
}


def get_private_media_root():
    """Return the absolute private storage directory outside public URLs."""
    return Path(getattr(settings, 'PRIVATE_MEDIA_ROOT', settings.BASE_DIR / 'private_media'))


@deconstructible
class PrivateDocumentStorage(FileSystemStorage):
    """FileSystemStorage that dynamically reads PRIVATE_MEDIA_ROOT (safe for tests and deployments)."""

    def __init__(self):
        super().__init__(base_url=None)

    @property
    def base_location(self):
        return str(get_private_media_root())

    @property
    def location(self):
        return os.path.abspath(self.base_location)


def get_private_document_storage():
    """Callable storage factory so migrations never hardcode machine-specific paths."""
    return PrivateDocumentStorage()


def _safe_org_upload_path(folder, filename):
    ext = os.path.splitext(filename or '')[1].lower()
    if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
        ext = '.bin'
    return f'{folder}/{uuid.uuid4().hex}{ext}'


def hospital_document_upload_path(instance, filename):
    return _safe_org_upload_path('hospitals', filename)


def blood_bank_document_upload_path(instance, filename):
    return _safe_org_upload_path('blood_banks', filename)


def validate_organization_document(uploaded_file):
    """Validate extension, size, optional MIME type, and magic bytes of an uploaded document."""
    if not uploaded_file:
        raise ValidationError('Supporting document upload is required.')

    if uploaded_file.size == 0:
        raise ValidationError('Uploaded document is empty. Please upload a valid file.')

    if uploaded_file.size > MAX_DOCUMENT_SIZE_BYTES:
        raise ValidationError('Document size must not exceed 5 MB.')

    original_name = os.path.basename(uploaded_file.name or '')
    ext = os.path.splitext(original_name)[1].lower()
    if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ValidationError('Only PDF, JPG, JPEG, and PNG documents are allowed.')

    content_type = getattr(uploaded_file, 'content_type', None)
    if content_type:
        norm_ct = content_type.split(';')[0].strip().lower()
        if norm_ct and norm_ct != 'application/octet-stream':
            if norm_ct not in ALLOWED_CONTENT_TYPES_BY_EXT[ext]:
                raise ValidationError(
                    f'File content type ({norm_ct}) does not match the {ext.upper()} extension.'
                )

    # Read magic bytes and rewind stream safely
    current_pos = uploaded_file.tell() if hasattr(uploaded_file, 'tell') else 0
    header = uploaded_file.read(16)
    if hasattr(uploaded_file, 'seek'):
        uploaded_file.seek(current_pos)

    expected_signatures = MAGIC_BYTES_BY_EXT[ext]
    if not any(header.startswith(sig) for sig in expected_signatures):
        raise ValidationError(
            f'Invalid {ext.upper()} file content. Please upload a genuine PDF, JPG, or PNG document.'
        )

    return uploaded_file
