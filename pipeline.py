"""
Main pipeline orchestrator.

PRIMARY OUTPUT: One Word document (.docx) per notebook, with figures
embedded inline and margin notes woven into the narrative.

Usage:
    python pipeline.py --notebook NB01            # process one notebook
    python pipeline.py --all                      # process every notebook found
    python pipeline.py --notebook NB01 --pages 1-10  # only pages 1-10
    python pipeline.py --notebook NB01 --resume   # skip pages already done
    python pipeline.py --notebook NB01 --dry-run  # estimate cost without calling APIs

Folder layout expected:
    JOURNALS_ROOT/
        NB01/masters/Journal 1 - 001.jpg
        NB01/masters/Journal 1 - 002.jpg
        NB02/masters/...

Outputs (per notebook):
    OUTPUT_ROOT/NB01/NB01.docx                     <- PRIMARY OUTPUT (Word doc)
    OUTPUT_ROOT/NB01/NB01.md                       <- assembled Markdown source
    OUTPUT_ROOT/NB01/figures/...png                <- cropped drawings
    OUTPUT_ROOT/NB01/pages/page_001.md             <- per-page transcripts
    OUTPUT_ROOT/NB01/manifest.json                 <- audit log + resume state
"""

from __future__ import annotations
import argparse
import json
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import config
import image_utils
from gemini_client import (
    transcribe_page, detect_figures, Figure, _build_client,
    classify_page_complexity,
)
from markdown_assembly import (
    PageData, assemble_notebook_markdown, assemble_notebook_prose,
    render_markdown_to_docx,
)


# ---------- Cost estimation ----------
# Approximate per-call costs based on public pricing.
# Update these if pricing changes.
COST_PER_TRANSCRIPTION = 0.012  # Gemini transcription, ~1700 in + 500 out
COST_PER_FIGURE_DETECT = 0.006  # Gemini figure detection
COST_PER_CLASSIFIER = 0.001     # Gemini complexity classifier (small image)
COST_PER_CLAUDE_PAGE = 0.060    # Claude Opus 4.7 complex-page transcription


def list_pages(notebook_dir: Path) -> list[Path]:
    """Find all JPG/PNG/TIFF page images in a notebook's masters/ folder, sorted."""
    masters = notebook_dir / "masters"
    if not masters.exists():
        # Fall back to the notebook dir itself
        masters = notebook_dir
    images = []
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.tif", "*.tiff",
                "*.JPG", "*.JPEG", "*.PNG", "*.TIF", "*.TIFF"):
        images.extend(masters.glob(ext))
    # Natural sort by trailing number in filename
    def page_key(p: Path):
        m = re.search(r"(\d+)(?!.*\d)", p.stem)
        return (int(m.group(1)) if m else 0, p.name)
    return sorted(images, key=page_key)


def parse_page_range(spec: str, max_n: int) -> set[int]:
    """Parse '1-10,15,20-25' style spec into a set of 1-indexed page numbers."""
    selected: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            selected.update(range(int(a), int(b) + 1))
        else:
            selected.add(int(part))
    return {p for p in selected if 1 <= p <= max_n}


def load_manifest(manifest_path: Path) -> dict:
    if manifest_path.exists():
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    return {"pages": {}, "totals": {}}


def save_manifest(manifest_path: Path, manifest: dict) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )


def process_one_page(
    page_num: int,
    image_path: Path,
    output_root: Path,
    figures_root: Path,
    gemini_client,
    claude_client,  # may be None
    notebook_name: str,
    proper_nouns_seen: list[str] | None = None,
    force_claude: bool = False,
) -> tuple[PageData, dict]:
    """
    Process a single page: classify complexity, route to appropriate engine,
    detect+crop figures.

    Returns (PageData, usage_dict).
    """
    print(f"  page {page_num:03d}: {image_path.name}")

    t0 = time.time()
    classifier_usage = {}
    is_complex = False
    complexity_reason = ""

    # ---- Call 0: complexity classifier (if Claude is enabled) ----
    use_claude = False
    if claude_client is not None and config.USE_CLAUDE_FOR_COMPLEX_PAGES:
        if force_claude:
            is_complex = True
            complexity_reason = "manual override (FORCE_CLAUDE_PAGES)"
            use_claude = True
            print(f"   • FORCED → Claude (complex layout)")
        else:
            try:
                verdict, classifier_usage = classify_page_complexity(
                    gemini_client, image_path,
                    model=config.GEMINI_MODEL,
                    fallback_model=config.GEMINI_FALLBACK_MODEL,
                )
                is_complex = verdict.is_complex
                complexity_reason = verdict.reason
                use_claude = is_complex
                tag = "COMPLEX → Claude" if is_complex else "simple → Gemini"
                print(f"   • classified: {tag} ({complexity_reason})")
            except Exception as e:
                print(f"   ! classifier failed: {e}; defaulting to Gemini")

    # ---- Transcription: route to Claude or Gemini ----
    transcription_usage = {}
    engine = "gemini"
    if use_claude:
        from claude_client import transcribe_complex_page
        try:
            html, transcription_usage = transcribe_complex_page(
                claude_client, image_path,
                model=config.CLAUDE_MODEL,
                long_edge_px=config.API_IMAGE_LONG_EDGE_CLAUDE,
                jpeg_quality=config.JPEG_QUALITY,
                proper_nouns_context=proper_nouns_seen or [],
            )
            content = html
            engine = "claude"
        except Exception as e:
            print(f"   ! Claude failed ({e}); falling back to Gemini")
            content, source_size, transcription_usage = transcribe_page(
                gemini_client, image_path,
                model=config.GEMINI_MODEL,
                fallback_model=config.GEMINI_FALLBACK_MODEL,
                long_edge_px=config.API_IMAGE_LONG_EDGE_GEMINI,
                jpeg_quality=config.JPEG_QUALITY,
                temperature=config.TEMPERATURE,
                thinking_budget=config.GEMINI_THINKING_BUDGET,
            )
            engine = "gemini"
    else:
        content, _, transcription_usage = transcribe_page(
            gemini_client, image_path,
            model=config.GEMINI_MODEL,
            fallback_model=config.GEMINI_FALLBACK_MODEL,
            long_edge_px=config.API_IMAGE_LONG_EDGE_GEMINI,
            jpeg_quality=config.JPEG_QUALITY,
            temperature=config.TEMPERATURE,
            thinking_budget=config.GEMINI_THINKING_BUDGET,
        )

    # ---- Figure detection (always via Gemini, regardless of transcription engine) ----
    figures, f_usage = detect_figures(
        gemini_client, image_path,
        model=config.GEMINI_MODEL,
        fallback_model=config.GEMINI_FALLBACK_MODEL,
        long_edge_px=config.API_IMAGE_LONG_EDGE_GEMINI,
        jpeg_quality=config.JPEG_QUALITY,
        temperature=config.TEMPERATURE,
    )

    # Need source image dimensions for figure validation
    from PIL import Image, ImageOps
    with Image.open(image_path) as _img:
        _img = ImageOps.exif_transpose(_img)
        src_w, src_h = _img.size

    figures = [
        f for f in figures
        if image_utils.is_valid_figure_box(
            f.box_2d, src_w, src_h,
            min_size_px=config.FIGURE_MIN_SIZE_PX,
        )
    ]

    # Filter by kind — by default, drop decorative doodles
    excluded_kinds: set[str] = set()
    if not getattr(config, "INCLUDE_DOODLES", False):
        excluded_kinds.add("doodle")
    if not getattr(config, "INCLUDE_OTHER", True):
        excluded_kinds.add("other")
    if excluded_kinds:
        before = len(figures)
        figures = [f for f in figures if f.kind not in excluded_kinds]
        dropped = before - len(figures)
        if dropped:
            print(f"   • filtered out {dropped} figure(s) of kind "
                  f"{sorted(excluded_kinds)}")

    if len(figures) > config.MAX_FIGURES_PER_PAGE:
        print(f"   ! page {page_num} returned {len(figures)} figures "
              f"(>{config.MAX_FIGURES_PER_PAGE}); truncating")
        figures = figures[: config.MAX_FIGURES_PER_PAGE]

    # ---- Crop figures from source image ----
    crop_paths: list[Path] = []
    captions: list[str] = []
    for i, fig in enumerate(figures, 1):
        crop_filename = f"{notebook_name}_p{page_num:03d}_fig{i:02d}.png"
        crop_path = figures_root / crop_filename
        try:
            image_utils.crop_figure_from_source(
                image_path, fig.box_2d, crop_path,
                pad_px=config.FIGURE_PAD_PX,
            )
            crop_paths.append(crop_path)
            captions.append(fig.caption)
        except Exception as e:
            print(f"   ! failed to crop figure {i}: {e}")
    figures = figures[: len(crop_paths)]

    elapsed = time.time() - t0
    print(f"   ✓ {elapsed:.1f}s, {len(figures)} figure(s), engine={engine}")

    page_data = PageData(
        page_number=page_num,
        source_image=image_path,
        markdown=content,  # may be markdown (gemini) or html (claude)
        figures=figures,
        figure_crop_paths=crop_paths,
        figure_captions=captions,
        engine=engine,
        complexity_reason=complexity_reason,
    )

    usage = {
        "engine": engine,
        "is_complex": is_complex,
        "complexity_reason": complexity_reason,
        "classifier": classifier_usage,
        "transcription": transcription_usage,
        "figure_detection": f_usage,
        "elapsed_sec": elapsed,
        "n_figures": len(figures),
    }
    return page_data, usage


def process_notebook(
    notebook_name: str,
    notebook_dir: Path,
    *,
    page_filter: set[int] | None = None,
    resume: bool = False,
    dry_run: bool = False,
) -> None:
    """Run the full pipeline for one notebook."""
    print(f"\n=== {notebook_name} ===")

    pages = list_pages(notebook_dir)
    if not pages:
        print(f"   no images found in {notebook_dir}")
        return

    n_total = len(pages)
    if page_filter is not None:
        active = [(i + 1, p) for i, p in enumerate(pages) if (i + 1) in page_filter]
    else:
        active = [(i + 1, p) for i, p in enumerate(pages)]

    print(f"   {len(active)}/{n_total} pages selected")

    # Cost estimate — Gemini for everyone, plus Claude for ~15% of pages on average
    n = len(active)
    claude_enabled = (
        config.USE_CLAUDE_FOR_COMPLEX_PAGES
        and not config.ANTHROPIC_API_KEY.startswith("PASTE_")
    )
    if claude_enabled:
        est_complex = max(1, int(n * 0.15))
        est_cost = (
            n * (COST_PER_TRANSCRIPTION + COST_PER_FIGURE_DETECT + COST_PER_CLASSIFIER)
            + est_complex * COST_PER_CLAUDE_PAGE
        )
        print(f"   estimated cost: ${est_cost:.2f} "
              f"(Gemini all + Claude on ~{est_complex} complex pages)")
    else:
        est_cost = n * (COST_PER_TRANSCRIPTION + COST_PER_FIGURE_DETECT)
        print(f"   estimated cost: ${est_cost:.2f} (Gemini only)")

    if config.MAX_BUDGET_USD is not None and est_cost > config.MAX_BUDGET_USD:
        print(f"   ! exceeds MAX_BUDGET_USD=${config.MAX_BUDGET_USD}; aborting")
        return

    if dry_run:
        print("   --dry-run: stopping before API calls")
        return

    output_dir = config.OUTPUT_ROOT / notebook_name
    figures_dir = output_dir / "figures"
    pages_dir = output_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    figures_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"
    manifest = load_manifest(manifest_path) if resume else {"pages": {}, "totals": {}}

    # Build clients
    gemini = _build_client(config.GEMINI_API_KEY)
    claude = None
    if claude_enabled:
        try:
            import anthropic
            claude = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
            print(f"   ✓ Claude client ready ({config.CLAUDE_MODEL}) "
                  f"for complex pages")
        except ImportError:
            print(f"   ! 'anthropic' package not installed — "
                  f"complex pages will use Gemini. "
                  f"Install with: pip install anthropic")
        except Exception as e:
            print(f"   ! Claude setup failed: {e}; complex pages will use Gemini")

    # Filter out already-done pages if resuming
    if resume:
        before = len(active)
        active = [(n, p) for (n, p) in active if str(n) not in manifest["pages"]]
        skipped = before - len(active)
        if skipped:
            print(f"   --resume: skipping {skipped} already-completed pages")

    # Force-Claude page list for this notebook
    forced_set = set(config.FORCE_CLAUDE_PAGES.get(notebook_name, []))

    # ---- Process pages in parallel ----
    # Note: proper-noun context across pages is best-effort. With concurrency,
    # we accumulate names from completed pages and pass them to subsequent pages.
    proper_nouns_seen: list[str] = []

    with ThreadPoolExecutor(max_workers=config.MAX_CONCURRENT_REQUESTS) as ex:
        futures = {
            ex.submit(
                process_one_page,
                page_num, image_path,
                output_dir, figures_dir,
                gemini, claude,
                notebook_name,
                list(proper_nouns_seen),  # snapshot at submission time
                page_num in forced_set,
            ): page_num
            for (page_num, image_path) in active
        }
        for fut in as_completed(futures):
            page_num = futures[fut]
            try:
                page_data, usage = fut.result()

                # Save per-page transcription
                ext = ".html" if page_data.engine == "claude" else ".md"
                page_md_path = pages_dir / f"page_{page_num:03d}{ext}"
                page_md_path.write_text(page_data.markdown, encoding="utf-8")

                # Harvest proper nouns for future pages
                try:
                    from claude_client import extract_proper_nouns
                    new_names = extract_proper_nouns(page_data.markdown)
                    for name in new_names:
                        if name not in proper_nouns_seen:
                            proper_nouns_seen.append(name)
                except Exception:
                    pass

                # Update manifest
                manifest["pages"][str(page_num)] = {
                    "image": str(page_data.source_image),
                    "markdown_path": str(page_md_path),
                    "engine": page_data.engine,
                    "complexity_reason": page_data.complexity_reason,
                    "figures": [
                        {
                            "id": f.figure_id,
                            "box_2d": f.box_2d,
                            "caption": cap,
                            "kind": f.kind,
                            "crop_path": str(cp),
                        }
                        for f, cap, cp in zip(
                            page_data.figures,
                            page_data.figure_captions,
                            page_data.figure_crop_paths,
                        )
                    ],
                    "usage": usage,
                }
                save_manifest(manifest_path, manifest)

            except Exception as e:
                print(f"   ! page {page_num} FAILED: {e}")
                traceback.print_exc()
                manifest["pages"][str(page_num)] = {"error": str(e)}
                save_manifest(manifest_path, manifest)

    # ---- Reload all pages from manifest (handles resume case) ----
    all_pages: list[PageData] = []
    for page_num_str, info in manifest["pages"].items():
        if "error" in info:
            continue
        page_num = int(page_num_str)
        page_md_path = Path(info["markdown_path"])
        content = page_md_path.read_text(encoding="utf-8") if page_md_path.exists() else ""
        figures = []
        captions = []
        crop_paths = []
        for fdata in info.get("figures", []):
            figures.append(Figure(
                figure_id=fdata["id"],
                box_2d=fdata["box_2d"],
                caption=fdata["caption"],
                kind=fdata["kind"],
                narrative_context="",
            ))
            captions.append(fdata["caption"])
            crop_paths.append(Path(fdata["crop_path"]))
        all_pages.append(PageData(
            page_number=page_num,
            source_image=Path(info["image"]),
            markdown=content,
            figures=figures,
            figure_crop_paths=crop_paths,
            figure_captions=captions,
            engine=info.get("engine", "gemini"),
            complexity_reason=info.get("complexity_reason", ""),
        ))

    if not all_pages:
        print("   no successfully processed pages; aborting docx assembly")
        return

    # ---- Assemble Markdown ----
    print(f"\n   assembling {len(all_pages)} pages into {notebook_name}.md")
    full_md = assemble_notebook_markdown(
        notebook_name, all_pages, figures_subdir="figures"
    )
    full_md_path = output_dir / f"{notebook_name}.md"
    full_md_path.write_text(full_md, encoding="utf-8")

    # ---- PRIMARY OUTPUT: render to .docx via Pandoc ----
    docx_path = output_dir / f"{notebook_name}.docx"
    try:
        render_markdown_to_docx(
            full_md_path, docx_path,
            resource_paths=[output_dir, figures_dir],
        )
        total_figs = sum(len(p.figures) for p in all_pages)
        print(f"\n   ============================================")
        print(f"   ✓ Word document: {docx_path}")
        print(f"     {len(all_pages)} pages, {total_figs} figures embedded")
        print(f"   ============================================")
    except FileNotFoundError:
        print("\n   !! pandoc not found in PATH — cannot create Word doc")
        print("      Install pandoc from https://pandoc.org/installing.html")
        print(f"      Markdown source is saved at {full_md_path}")
    except Exception as e:
        print(f"   !! Word doc creation failed: {e}")
        print(f"      Markdown source is saved at {full_md_path}")

    # ---- SECONDARY OUTPUT: prose mode (continuous archival format) ----
    if getattr(config, "EMIT_PROSE_DOCX", False):
        print(f"\n   building prose-mode {notebook_name}_prose.docx")
        prose_md = assemble_notebook_prose(
            notebook_name, all_pages, figures_subdir="figures"
        )
        prose_md_path = output_dir / f"{notebook_name}_prose.md"
        prose_md_path.write_text(prose_md, encoding="utf-8")

        prose_docx_path = output_dir / f"{notebook_name}_prose.docx"
        try:
            render_markdown_to_docx(
                prose_md_path, prose_docx_path,
                resource_paths=[output_dir, figures_dir],
            )
            # Count how many pages were kept (not blank)
            from markdown_assembly import _is_blank_page, weave_figures_into_markdown, _strip_complex_layout_note
            kept = 0
            for p in all_pages:
                content = (
                    p.markdown if p.engine == "claude"
                    else weave_figures_into_markdown(p, figures_subdir="figures")
                )
                content = _strip_complex_layout_note(content)
                if not _is_blank_page(content):
                    kept += 1
            dropped = len(all_pages) - kept
            print(f"   ✓ prose Word document: {prose_docx_path}")
            print(f"     {kept} pages kept, {dropped} blank pages omitted")
        except FileNotFoundError:
            print("   !! pandoc not found — prose .docx not created")
        except Exception as e:
            print(f"   !! prose .docx creation failed: {e}")


def main():
    p = argparse.ArgumentParser(description="Journal OCR pipeline → Word docs")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--notebook", help="Single notebook subfolder name (e.g. 'NB01')")
    g.add_argument("--all", action="store_true", help="Process every notebook found")
    p.add_argument("--pages", help="Page range, e.g. '1-10' or '1,3,5-9'")
    p.add_argument("--resume", action="store_true",
                   help="Skip pages already in manifest.json")
    p.add_argument("--dry-run", action="store_true",
                   help="Estimate cost without calling APIs")
    args = p.parse_args()

    if args.notebook:
        notebook_dir = config.JOURNALS_ROOT / args.notebook
        if not notebook_dir.exists():
            print(f"!! {notebook_dir} does not exist")
            sys.exit(1)
        page_filter = None
        if args.pages:
            n_pages = len(list_pages(notebook_dir))
            page_filter = parse_page_range(args.pages, n_pages)
        process_notebook(args.notebook, notebook_dir,
                         page_filter=page_filter,
                         resume=args.resume,
                         dry_run=args.dry_run)
    else:  # --all
        candidates = sorted([
            d for d in config.JOURNALS_ROOT.iterdir()
            if d.is_dir() and not d.name.startswith(".")
            and d.name != config.OUTPUT_ROOT.name
        ])
        if not candidates:
            print("!! no notebook subfolders found")
            sys.exit(1)
        print(f"found {len(candidates)} notebook(s): {[c.name for c in candidates]}")
        for d in candidates:
            try:
                process_notebook(d.name, d,
                                 resume=args.resume,
                                 dry_run=args.dry_run)
            except Exception as e:
                print(f"!! notebook {d.name} failed: {e}")
                traceback.print_exc()


if __name__ == "__main__":
    main()
