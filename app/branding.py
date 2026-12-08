"""Secure tenant-scoped logo upload and retrieval for subscriber branding.

Stores logos at: <app.instance_path>/branding/<organization_id>/<uuid4>.<ext>
Security rules:
  - Strict whitelist: PNG, JPEG, WEBP only (NO SVG to eliminate stored XSS)
  - Magic-byte signature check (rejects disguised HTML/JS/PHP files)
  - Strict 2 MB size cap
  - Random UUID filename (never trusts user-supplied filenames)
"""
import os
import uuid

ALLOWED_LOGO_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB


class BrandingUploadError(Exception):
    pass


def _detect_image_ext(header_bytes: bytes):
    """Returns canonical extension if magic bytes match PNG/JPEG/WEBP, else None."""
    if header_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(header_bytes) >= 12 and header_bytes[0:4] == b"RIFF" and header_bytes[8:12] == b"WEBP":
        return "webp"
    return None


def logo_path(app, organization_id, filename):
    """Returns the absolute filesystem path for a stored org logo, or None."""
    if not filename:
        return None
    safe_name = os.path.basename(filename)
    if safe_name != filename or ".." in filename:
        return None
    return os.path.join(app.instance_path, "branding", str(organization_id), safe_name)


def save_org_logo(app, organization_id, file_storage):
    """Validates and saves an uploaded logo image. Returns stored filename."""
    if not file_storage or not file_storage.filename:
        raise BrandingUploadError("Choose a PNG, JPG, or WEBP logo image to upload.")

    ext = file_storage.filename.rsplit(".", 1)[-1].lower() if "." in file_storage.filename else ""
    if ext not in ALLOWED_LOGO_EXTENSIONS:
        raise BrandingUploadError("Only PNG, JPG, and WEBP logo files are allowed (SVG is blocked for security).")

    data = file_storage.read(MAX_LOGO_BYTES + 1)
    if not data:
        raise BrandingUploadError("Uploaded logo file is empty.")
    if len(data) > MAX_LOGO_BYTES:
        raise BrandingUploadError("Logo image must be 2 MB or smaller.")

    detected = _detect_image_ext(data[:16])
    if not detected:
        raise BrandingUploadError("File content is not a valid PNG, JPG, or WEBP image.")

    # Full decode verification with Pillow to reject corrupted or polyglot images
    try:
        import io
        from PIL import Image as PILImage
        with PILImage.open(io.BytesIO(data)) as im:
            im.load()
            w, h = im.size
            if w <= 0 or h <= 0 or w > 4096 or h > 4096:
                raise BrandingUploadError("Logo dimensions must be between 1x1 and 4096x4096 pixels.")
    except BrandingUploadError:
        raise
    except Exception:
        raise BrandingUploadError("Uploaded image file is corrupted or unreadable.")

    folder = os.path.join(app.instance_path, "branding", str(organization_id))
    os.makedirs(folder, exist_ok=True)
    stored_name = f"logo_{uuid.uuid4().hex}.{detected}"
    full_path = os.path.join(folder, stored_name)
    with open(full_path, "wb") as fh:
        fh.write(data)
    return stored_name


def delete_org_logo(app, organization_id, filename):
    path = logo_path(app, organization_id, filename)
    if path and os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass
