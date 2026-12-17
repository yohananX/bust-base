"""Shared server-side validation for uploaded image files."""

from PIL import Image
from django.core.exceptions import ValidationError

ALLOWED_IMAGE_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp"}
MAX_IMAGE_UPLOAD_SIZE = 5 * 1024 * 1024  # 5 MB


def validate_image_upload(
    upload,
    *,
    allowed_types=ALLOWED_IMAGE_CONTENT_TYPES,
    max_size=MAX_IMAGE_UPLOAD_SIZE,
    label="image",
):
    """Reject non-image, oversized or spoofed uploads before saving to storage.

    Checks the declared content type, size and Pillow's structural verification
    (the latter does not trust the filename or content type).
    """
    if upload is None:
        return
    content_type = (getattr(upload, "content_type", "") or "").lower()
    if content_type not in allowed_types:
        raise ValidationError("Upload a PNG, JPG or WebP image.")
    if getattr(upload, "size", 0) > max_size:
        raise ValidationError("The file is too large (max 5 MB).")
    try:
        image = Image.open(upload)
        image.verify()
    except Exception as exc:
        raise ValidationError(f"That file is not a valid {label}.") from exc
    finally:
        try:
            upload.seek(0)
        except Exception:
            pass
