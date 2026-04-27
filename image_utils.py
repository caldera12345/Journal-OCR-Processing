"""
Image preparation utilities.

Handles the JPG-from-CZUR -> resized-JPEG-for-API pipeline, with EXIF
orientation stripping (critical — Gemini's bounding box bug per
https://simonwillison.net/2024/Aug/26/gemini-bounding-box-visualization/).
"""

from __future__ import annotations
from pathlib import Path
from PIL import Image, ImageOps
import io
import base64


def prepare_for_api(source_path: Path, long_edge_px: int = 1568,
                    quality: int = 92) -> tuple[bytes, tuple[int, int]]:
    """
    Load a CZUR JPG, apply+strip EXIF orientation, resize to <=long_edge_px
    on the long side, and return (jpeg_bytes, (orig_w, orig_h)).

    The original (orig_w, orig_h) is what we need for converting Gemini's
    0–1000 normalized bbox back into source pixel coordinates.
    """
    with Image.open(source_path) as img:
        # Apply any EXIF orientation, then strip it. This prevents Gemini
        # from returning bboxes in the wrong frame.
        img = ImageOps.exif_transpose(img)
        orig_w, orig_h = img.size

        # Resize preserving aspect ratio
        img.thumbnail((long_edge_px, long_edge_px), Image.LANCZOS)

        # Save to in-memory JPEG
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
        return buf.getvalue(), (orig_w, orig_h)


def jpeg_b64(jpeg_bytes: bytes) -> str:
    """Base64-encode JPEG bytes for inline API submission."""
    return base64.standard_b64encode(jpeg_bytes).decode("ascii")


def crop_figure_from_source(
    source_path: Path,
    box_2d_normalized: list[int],  # [y_min, x_min, y_max, x_max] in 0-1000
    output_path: Path,
    pad_px: int = 20,
) -> tuple[int, int, int, int]:
    """
    Crop a figure from the original source image (full resolution),
    using Gemini's normalized 0-1000 coordinates.

    Returns the actual pixel box used (for logging/QC).
    """
    with Image.open(source_path) as img:
        img = ImageOps.exif_transpose(img)
        w, h = img.size

        y0, x0, y1, x1 = box_2d_normalized
        left = int(x0 / 1000.0 * w)
        upper = int(y0 / 1000.0 * h)
        right = int(x1 / 1000.0 * w)
        lower = int(y1 / 1000.0 * h)

        # Add padding, clip to image bounds
        left = max(0, left - pad_px)
        upper = max(0, upper - pad_px)
        right = min(w, right + pad_px)
        lower = min(h, lower + pad_px)

        crop = img.crop((left, upper, right, lower))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # PNG preserves line-art quality of sketches better than JPEG
        crop.save(output_path, "PNG", optimize=True)

        return (left, upper, right, lower)


def is_valid_figure_box(box_2d_normalized: list[int],
                        source_w: int, source_h: int,
                        min_size_px: int = 50) -> bool:
    """Check if a bbox is large enough to plausibly be a real figure."""
    y0, x0, y1, x1 = box_2d_normalized
    w_px = (x1 - x0) / 1000.0 * source_w
    h_px = (y1 - y0) / 1000.0 * source_h
    return w_px >= min_size_px and h_px >= min_size_px
