"""
Calibration script — run this on ONE page before processing all 1,200.

What it does:
  1. Picks one page from your notebooks
  2. Runs both Gemini calls (transcription + figure detection)
  3. Draws the returned bounding boxes onto the source image and saves it
     so you can visually verify the boxes land where they should
  4. Prints the transcription
  5. Saves cropped figures so you can verify the crops are sensible

Usage:
    python calibrate.py path/to/one/page.jpg
    python calibrate.py path/to/one/page.jpg --output ./calibration_output

Look at the output and confirm:
  - Transcription is accurate
  - Bounding boxes drawn on the visualization image actually surround the drawings
  - Cropped figure files contain the right content with reasonable padding

If anything is off, adjust prompts in gemini_client.py before scaling up.
"""

from __future__ import annotations
import argparse
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont, ImageOps

import config
import image_utils
from gemini_client import (
    transcribe_page, detect_figures, _build_client,
)


def draw_bboxes(image_path: Path, figures: list, output_path: Path) -> None:
    """Visualize Gemini's bounding boxes on the source image."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        w, h = img.size
        draw = ImageDraw.Draw(img)

        try:
            font = ImageFont.truetype("arial.ttf", size=max(20, w // 80))
        except (OSError, IOError):
            font = ImageFont.load_default()

        for i, fig in enumerate(figures, 1):
            y0, x0, y1, x1 = fig.box_2d
            left = int(x0 / 1000.0 * w)
            top = int(y0 / 1000.0 * h)
            right = int(x1 / 1000.0 * w)
            bottom = int(y1 / 1000.0 * h)

            # Bright outline + label
            draw.rectangle([left, top, right, bottom], outline="red", width=4)
            label = f"#{i}: {fig.kind} — {fig.caption[:40]}"
            text_y = max(0, top - max(24, w // 80) - 4)
            # White rect under text for legibility
            try:
                bbox = draw.textbbox((left, text_y), label, font=font)
                draw.rectangle(bbox, fill="white")
            except Exception:
                pass
            draw.text((left, text_y), label, fill="red", font=font)

        img.save(output_path, "JPEG", quality=85)
        print(f"  visualization → {output_path}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("image", help="Path to a single journal page JPG")
    p.add_argument("--output", default="./calibration_output",
                   help="Output folder")
    args = p.parse_args()

    image_path = Path(args.image)
    if not image_path.exists():
        print(f"!! {image_path} does not exist")
        sys.exit(1)

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    if config.GEMINI_API_KEY.startswith("PASTE_"):
        print("!! GEMINI_API_KEY not set in config.py")
        sys.exit(1)

    print(f"calibrating with: {image_path}")
    client = _build_client(config.GEMINI_API_KEY)

    # ---- Transcription ----
    print("\n[1/2] transcription...")
    markdown, source_size, t_usage = transcribe_page(
        client, image_path,
        model=config.GEMINI_MODEL,
        fallback_model=config.GEMINI_FALLBACK_MODEL,
        long_edge_px=config.API_IMAGE_LONG_EDGE,
        jpeg_quality=config.JPEG_QUALITY,
        temperature=config.TEMPERATURE,
        thinking_budget=config.GEMINI_THINKING_BUDGET,
    )
    md_path = out_dir / f"{image_path.stem}_transcription.md"
    md_path.write_text(markdown, encoding="utf-8")
    print(f"  source size: {source_size[0]} x {source_size[1]}")
    print(f"  tokens: {t_usage}")
    print(f"  saved → {md_path}")
    print("\n--- transcription ---")
    print(markdown)
    print("--- end transcription ---")

    # ---- Figure detection ----
    print("\n[2/2] figure detection...")
    figures, f_usage = detect_figures(
        client, image_path,
        model=config.GEMINI_MODEL,
        fallback_model=config.GEMINI_FALLBACK_MODEL,
        long_edge_px=config.API_IMAGE_LONG_EDGE,
        jpeg_quality=config.JPEG_QUALITY,
        temperature=config.TEMPERATURE,
    )
    print(f"  detected {len(figures)} figure(s)")
    print(f"  tokens: {f_usage}")

    if figures:
        for i, fig in enumerate(figures, 1):
            print(f"  #{i}: {fig.kind} — {fig.caption}")
            print(f"       box_2d={fig.box_2d}, context='{fig.narrative_context}'")

        # Visualize
        viz_path = out_dir / f"{image_path.stem}_bboxes.jpg"
        draw_bboxes(image_path, figures, viz_path)

        # Crop
        crops_dir = out_dir / "crops"
        crops_dir.mkdir(exist_ok=True)
        for i, fig in enumerate(figures, 1):
            crop_path = crops_dir / f"{image_path.stem}_fig{i:02d}.png"
            image_utils.crop_figure_from_source(
                image_path, fig.box_2d, crop_path,
                pad_px=config.FIGURE_PAD_PX,
            )
            print(f"  crop → {crop_path}")

    # ---- Cost estimate ----
    cost_t = (t_usage.get("prompt_tokens", 0) * 2.0 / 1e6 +
              t_usage.get("output_tokens", 0) * 12.0 / 1e6)
    cost_f = (f_usage.get("prompt_tokens", 0) * 2.0 / 1e6 +
              f_usage.get("output_tokens", 0) * 12.0 / 1e6)
    print(f"\nestimated this page cost: ${cost_t + cost_f:.4f}")
    print(f"projection for 1,200 pages: ${(cost_t + cost_f) * 1200:.2f}")


if __name__ == "__main__":
    main()
