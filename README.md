# Journal OCR Pipeline

End-to-end pipeline that takes JPG scans of handwritten journals from a CZUR ET24 Pro and produces:

**One Word document (.docx) per notebook**, with figures embedded inline and margin notes woven into the narrative.

Powered by **Gemini 3 Pro** for normal pages, with optional automatic routing to **Claude Opus 4.7** for pages with complex spatial layouts (family trees, marginalia, multi-column with curly braces, etc.).

---

## Prerequisites

1. **Windows 11** (works on Mac/Linux too, but setup script is Windows-specific)
2. **Python 3.11+** — https://www.python.org/downloads/
   - During install, check **"Add Python to PATH"**
3. **Pandoc** — https://pandoc.org/installing.html (required to produce the Word doc)
4. **Google Gemini API key** — https://aistudio.google.com/apikey
   - Requires a Google Cloud project with billing enabled
5. **Anthropic API key (optional)** — https://console.anthropic.com/
   - Used only for pages with complex spatial layouts. Skip if you only want Gemini.
   - Minimum $5 deposit
6. **Budget**: ~$25-30 USD total for 12 notebooks × ~100 pages (with Claude routing enabled)

---

## One-time setup

```cmd
cd C:\path\to\journal_pipeline
setup.bat
```

This creates a virtual environment, installs the Python packages, and copies `config.example.py` to `config.py`. Open `config.py` in any text editor and fill in:

```python
GEMINI_API_KEY = "AIzaSy..."
ANTHROPIC_API_KEY = "sk-ant-..."  # optional, leave as PASTE_... to disable
JOURNALS_ROOT = Path(r"C:\Journals")
OUTPUT_ROOT = Path(r"C:\Journals\output")

USE_CLAUDE_FOR_COMPLEX_PAGES = True  # set False to disable Claude routing
```

---

## How the routing works

For each page, the pipeline runs a **cheap classifier call** (~$0.001) that decides whether the page has complex spatial structure:

- **Simple page** (linear text, simple lists, ordinary journal entry) → transcribed by Gemini 3 Pro, output as Markdown.
- **Complex page** (family tree, marginalia in margins + main column, curly-brace groupings, circled annotations, multi-column relationships) → transcribed by Claude Opus 4.7, output as Pandoc grid tables that render as native Word tables in the final .docx.

Both engines feed into the same Pandoc → .docx pipeline, so the final Word document mixes prose pages and structured table pages naturally.

You can also **force specific pages** through Claude regardless of the classifier:

```python
# In config.py — useful for retrying pages you don't like
FORCE_CLAUDE_PAGES = {
    "NB01": [5, 6, 7],   # always send pages 5-7 of NB01 to Claude
    "NB02": [12],
}
```

---

## Folder layout

```
C:\Journals\
    NB01\masters\Journal 1-001.jpg
    NB01\masters\Journal 1-002.jpg
    ...
    NB02\masters\Journal 2-001.jpg
    ...
    output\          <- pipeline writes here
```

---

## Step 1: Calibrate on ONE page first

```cmd
.venv\Scripts\activate.bat
python calibrate.py "C:\Journals\NB01\masters\Journal 1-042.jpg"
```

Pick a page with at least one drawing on it so you can sanity-check figure detection. Outputs go to `./calibration_output/`. If results look good, proceed.

---

## Step 2: Test run — first 5-7 pages of one notebook

```cmd
python pipeline.py --notebook NB01 --pages 1-7
```

Check the output in `C:\Journals\output\NB01\`:

- **`NB01.docx`** ← THE PRIMARY OUTPUT
- `NB01.md` — assembled Markdown source
- `figures\NB01_p001_fig01.png` — cropped figures
- `pages\page_001.md` — per-page transcripts (`.html` if Claude was used)
- `manifest.json` — audit log; tracks which engine ran on which page

Open `NB01.docx` in Word and verify the complex pages (e.g., family trees) now have proper tables.

---

## Step 3: Full notebook or full collection

```cmd
python pipeline.py --notebook NB01
python pipeline.py --all
```

If a page fails partway through, resume:

```cmd
python pipeline.py --notebook NB01 --resume
```

---

## Other commands

```cmd
REM Estimate cost without calling APIs
python pipeline.py --notebook NB01 --dry-run

REM Process a specific subset of pages
python pipeline.py --notebook NB01 --pages 10-20,35,40-50

REM Re-process a notebook from scratch
del C:\Journals\output\NB01\manifest.json
python pipeline.py --notebook NB01

REM Re-process just a few pages with new prompts (delete just those entries)
REM (edit manifest.json, remove the entries for pages 5-7, then run --resume)
python pipeline.py --notebook NB01 --resume
```

---

## What the Word doc looks like

Each notebook gets one .docx containing:

- A title heading with the notebook name
- Each page as a level-2 heading ("Page 1", "Page 2", ...)
- For simple pages: transcribed text with margin notes woven inline (HTML comments preserve the boundaries)
- For complex pages: a small note saying "Complex layout — preserved via spatial transcription," followed by the Pandoc grid table that renders as a native Word table with proper columns
- Figures rendered as Word's native numbered figures with captions, sized to 4 inches wide
- Horizontal rules between pages

---

## Troubleshooting

**"GEMINI_API_KEY not set"** — edit `config.py`.

**"pandoc not found"** — install from https://pandoc.org/installing.html.

**Claude routing not happening** — verify `USE_CLAUDE_FOR_COMPLEX_PAGES = True` and that `ANTHROPIC_API_KEY` is set (not the `PASTE_...` placeholder). Run `pip install anthropic` if needed.

**"quota exceeded" / "rate limit"** — lower `MAX_CONCURRENT_REQUESTS` from 4 to 2 or 1.

**Bounding boxes are slightly off** — increase `FIGURE_PAD_PX` from 20 to 40.

**Lots of false-positive figures detected** — edit `FIGURE_DETECTION_PROMPT` in `gemini_client.py` to be more conservative, or raise `FIGURE_MIN_SIZE_PX`.

**Classifier sending wrong pages to Claude** — edit `CLASSIFIER_PROMPT` in `gemini_client.py`. To force-include specific pages: add them to `FORCE_CLAUDE_PAGES` in `config.py`.

**Want to retry just failed pages** — they're tagged with `"error"` in `manifest.json`. Delete those entries, then run `--resume`.

---

## Files

| File | Purpose |
|---|---|
| `config.example.py` | Template config; copy to `config.py` and fill in |
| `pipeline.py` | Main orchestrator |
| `calibrate.py` | Test on one page before scaling up |
| `gemini_client.py` | Gemini API wrappers + transcription, figure detection, complexity classifier |
| `claude_client.py` | Claude API wrapper for complex pages, proper-noun extraction |
| `image_utils.py` | EXIF stripping, resize, bbox→pixel conversion, cropping |
| `markdown_assembly.py` | Combine pages, run Pandoc with grid_tables enabled |
| `requirements.txt` | Python dependencies |
| `setup.bat` | One-time Windows setup |

---

## Cost summary

For 12 notebooks × ~100 pages = ~1,200 pages:

| Mode | Estimated cost |
|---|---|
| Gemini only | $15-20 |
| Gemini + Claude routing (recommended) | $25-30 |
| Gemini + Claude on every page (not recommended) | $80-100 |
