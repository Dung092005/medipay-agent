"""Attachment validation, metadata stripping, and anonymous renaming for feedback."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from io import BytesIO

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

MAX_ATTACHMENTS_PER_MESSAGE = 3
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MB
_MAX_IMAGE_PIXELS = 25_000_000
_READ_CHUNK_SIZE = 256 * 1024

ALLOWED_ATTACHMENT_MIMES = frozenset({"image/jpeg", "image/png", "application/pdf"})


@dataclass(frozen=True)
class ProcessedAttachment:
    """Validated, metadata-stripped attachment ready for database persistence."""

    file_name: str
    mime_type: str
    size_bytes: int
    data: bytes


def _detect_magic_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _strip_jpeg_metadata(raw: bytes) -> bytes:
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
    try:
        with Image.open(BytesIO(raw)) as img:
            if img.format != "JPEG":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Nội dung tệp ảnh JPG không hợp lệ",
                )
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode not in {"RGB", "L"}:
                transposed = transposed.convert("RGB")
            # Reconstruct from raw pixel bytes so EXIF, XMP, IPTC, comments, and
            # embedded profiles are completely stripped.
            clean = Image.frombytes(transposed.mode, transposed.size, transposed.tobytes())
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Không thể đọc tệp ảnh JPG",
        ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit

    for quality in (90, 80, 70):
        buf = BytesIO()
        clean.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= MAX_ATTACHMENT_BYTES:
            return data
    raise HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail="Tệp ảnh vượt quá giới hạn 5 MB sau khi xử lý",
    )


def _strip_png_metadata(raw: bytes) -> bytes:
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
    try:
        with Image.open(BytesIO(raw)) as img:
            if img.format != "PNG":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Nội dung tệp ảnh PNG không hợp lệ",
                )
            img.load()
            if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
                converted = img.convert("RGBA")
            elif img.mode == "L":
                converted = img
            else:
                converted = img.convert("RGB")
            clean = Image.frombytes(converted.mode, converted.size, converted.tobytes())
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Không thể đọc tệp ảnh PNG",
        ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit

    for compress_level in (6, 9):
        buf = BytesIO()
        clean.save(buf, format="PNG", optimize=True, compress_level=compress_level)
        data = buf.getvalue()
        if len(data) <= MAX_ATTACHMENT_BYTES:
            return data
    raise HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail="Tệp ảnh vượt quá giới hạn 5 MB sau khi xử lý",
    )


def _strip_pdf_metadata(raw: bytes) -> bytes:
    try:
        reader = PdfReader(BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Không hỗ trợ tệp PDF có mật khẩu bảo vệ",
            )
        if len(reader.pages) == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Tệp PDF không có trang nào",
            )
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        # Clear document info dictionary and remove any XMP metadata stream.
        writer.add_metadata(
            {
                "/Author": "",
                "/Creator": "",
                "/Producer": "",
                "/Subject": "",
                "/Title": "",
                "/Keywords": "",
            }
        )
        root = writer._root_object
        if NameObject("/Metadata") in root:
            del root[NameObject("/Metadata")]
        writer._info = None
        buf = BytesIO()
        writer.write(buf)
        data = buf.getvalue()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tệp PDF không hợp lệ hoặc bị hỏng",
        ) from exc

    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Tệp PDF vượt quá giới hạn 5 MB",
        )
    return data


def sanitize_attachment_bytes(raw: bytes, *, index: int) -> ProcessedAttachment:
    """Validate file magic/content, strip EXIF/PDF metadata, and generate an anonymous name."""
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tệp đính kèm rỗng không hợp lệ",
        )
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Mỗi tệp đính kèm không được vượt quá 5 MB",
        )

    detected_mime = _detect_magic_mime(raw)
    if detected_mime == "image/jpeg":
        cleaned = _strip_jpeg_metadata(raw)
        ext = "jpg"
    elif detected_mime == "image/png":
        cleaned = _strip_png_metadata(raw)
        ext = "png"
    elif detected_mime == "application/pdf":
        cleaned = _strip_pdf_metadata(raw)
        ext = "pdf"
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Chỉ chấp nhận tệp JPG, PNG hoặc PDF hợp lệ",
        )

    anonymous_name = f"dinh-kem-{index}-{uuid.uuid4().hex[:8]}.{ext}"
    return ProcessedAttachment(
        file_name=anonymous_name,
        mime_type=detected_mime,
        size_bytes=len(cleaned),
        data=cleaned,
    )


async def read_upload_bounded(upload: UploadFile) -> bytes:
    """Read an uploaded file incrementally without buffering oversized payloads."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_ATTACHMENT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Mỗi tệp đính kèm không được vượt quá 5 MB",
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def process_uploaded_attachments(
    files: list[UploadFile] | None,
    *,
    existing_count: int = 0,
) -> list[ProcessedAttachment]:
    """Validate and sanitize uploaded feedback attachments."""
    uploads = files or []
    if existing_count + len(uploads) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Mỗi tin nhắn chỉ được đính kèm tối đa {MAX_ATTACHMENTS_PER_MESSAGE} tệp",
        )
    processed: list[ProcessedAttachment] = []
    for offset, upload in enumerate(uploads, start=1):
        raw = await read_upload_bounded(upload)
        processed.append(sanitize_attachment_bytes(raw, index=existing_count + offset))
    return processed
