# Features

Hybrid OCR pipeline that turns handwritten journal scans into Word documents — Gemini 3 Pro for prose, Claude Opus 4.7 for spatial layouts, with automatic per-page routing.

End-to-end pipeline that ingests JPG scans of handwritten journals (built around the CZUR ET24 Pro workflow) and emits one `.docx` per notebook. Gemini 3 Pro handles transcription and figure detection on ordinary pages; a cheap classifier reroutes pages with complex spatial layout — family trees, marginalia, curly-brace groupings, circled annotations — to Claude Opus 4.7, which preserves structure as Pandoc grid tables that render as native Word tables. Figures are detected, cropped from the source image, and embedded inline.

---

## Transcription

- Gemini 3 Pro primary engine with Gemini 2.5 Pro fallback on transient failures
- Markdown output with strikethroughs, italics, illegibility brackets, and inline date-as-heading promotion
- Marginalia and rotated text woven into the narrative with HTML-comment boundaries so the original structure is recoverable
- Explicit `[BLANK PAGE]` handling

## Complex-layout routing (Claude Opus 4.7)

- Per-page complexity classifier (downscaled image, ~$0.001/page) decides routing automatically
- Complex pages emit Pandoc grid tables (3-column: left margin / main / right margin) that render as real Word tables
- Proper-noun context carried forward across pages of the same notebook to disambiguate consistent spellings (Krochmaul, Frishman, etc.)
- `FORCE_CLAUDE_PAGES` config for manual overrides when the classifier is wrong

## Figure handling

- Separate detection pass returns structured bboxes (Pydantic-validated, normalized 0–1000)
- High-threshold prompt: stars, underlines, emphasis-boxes, dingbats are excluded; deliberate drawings/maps/diagrams are kept
- Crops taken from the full-res source (not the downscaled API image), with configurable padding
- EXIF orientation applied and stripped before any API call to avoid the known Gemini bbox-frame bug
- `kind`-based filter (`drawing` / `diagram` / `map` / `chart` / `doodle` / `other`) with toggles for doodles and other
- `narrative_context` quote captured for each figure to anchor placement in prose mode

## Output

- Pandoc → `.docx` with `implicit_figures + raw_html + grid_tables` extensions
- Two-document mode: per-page `<NB>.docx` with `## Page N` headings, plus optional `<NB>_prose.docx` that drops blank pages, removes page headings, inserts small inline `[p.N]` markers, and flows continuous prose across page boundaries
- Figures embedded as native Word numbered figures with captions, sized to 4 in. wide

## Operations

- `calibrate.py` for single-page sanity checks (visualizes bboxes, dumps crops, projects 1,200-page cost)
- `manifest.json` audit log tracks which engine ran on which page and supports `--resume` after partial failures
- Page-range selection (`--pages 10-20,35,40-50`), per-notebook or `--all`, and `--dry-run` cost estimation
- Concurrency cap (`MAX_CONCURRENT_REQUESTS`) and a hard `MAX_BUDGET_USD` ceiling
- Exponential-backoff retry on transient errors; permanent errors (auth, quota) fail fast

## Setup

- `setup.bat` one-shot Windows installer; verifies Python and Pandoc on PATH, builds venv, installs deps, scaffolds `config.py` from the example
- Cross-platform Python (paths use `pathlib`); only the setup script is Windows-specific
