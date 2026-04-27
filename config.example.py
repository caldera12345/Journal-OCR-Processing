"""
Journal OCR Pipeline — Configuration

Copy this file to `config.py` and fill in your API keys and paths.
NEVER commit config.py to git — it contains secrets.
"""

from pathlib import Path

# ---------- API Keys ----------
# Gemini (primary OCR engine) — get from https://aistudio.google.com/apikey
GEMINI_API_KEY = "PASTE_YOUR_GEMINI_KEY_HERE"

# Anthropic (used ONLY for complex spatial-layout pages, see USE_CLAUDE_FOR_COMPLEX_PAGES below)
# Get from https://console.anthropic.com/
# Leave as PASTE_... if you don't want to use Claude — pipeline will skip it.
ANTHROPIC_API_KEY = "PASTE_YOUR_ANTHROPIC_KEY_HERE"

# ---------- Models ----------
GEMINI_MODEL = "gemini-3-pro-preview"
GEMINI_FALLBACK_MODEL = "gemini-2.5-pro"
CLAUDE_MODEL = "claude-opus-4-7"

# ---------- Paths ----------
JOURNALS_ROOT = Path(r"C:\Journals")
OUTPUT_ROOT = Path(r"C:\Journals\output")

# ---------- Image processing ----------
API_IMAGE_LONG_EDGE_GEMINI = 1568   # px; safe size for Gemini
API_IMAGE_LONG_EDGE_CLAUDE = 2576   # px; native size for Claude Opus 4.7
JPEG_QUALITY = 92

# Backward compat: pipeline.py still references API_IMAGE_LONG_EDGE for Gemini calls
API_IMAGE_LONG_EDGE = API_IMAGE_LONG_EDGE_GEMINI

# ---------- Pipeline behavior ----------
TEMPERATURE = 0.0
GEMINI_THINKING_BUDGET = 128
FIGURE_MIN_SIZE_PX = 50
FIGURE_PAD_PX = 20
MAX_FIGURES_PER_PAGE = 10

# Figure-kind filter: which classifications get embedded in the .docx?
# The detection prompt asks the model to label each figure as:
#   drawing | diagram | map | chart | doodle | other
# By default, decorative pen marks ('doodle') are filtered out.
# Set INCLUDE_DOODLES = True if you actually want stars, smileys, etc.
# preserved as embedded images.
INCLUDE_DOODLES = False
INCLUDE_OTHER = True   # 'other' is rare and usually meaningful when it occurs

# ---------- Output formats ----------
# When True, the pipeline produces an additional `<NB>_prose.docx`
# alongside the standard per-page `<NB>.docx`. The prose version:
#   - drops `## Page N` headings; uses small inline `[p.N]` markers instead
#   - omits genuinely blank pages
#   - flows continuous prose across page boundaries
#   - inserts horizontal rules between page boundaries
#   - keeps figure callouts inline AND embeds the figure images
#   - drops the "[Complex layout — preserved...]" notes
# Set to False if you only want the standard per-page output.
EMIT_PROSE_DOCX = True

# ---------- Complex page routing (NEW) ----------
# When True, every page is first classified as "simple" or "complex".
# Complex pages (family trees, marginalia-heavy, multi-column with curly braces,
# circled annotations, etc.) are re-routed to Claude Opus 4.7 which produces
# HTML output preserving spatial structure.
# Simple pages stay on Gemini. Saves ~80-90% on Claude costs.
USE_CLAUDE_FOR_COMPLEX_PAGES = True

# Force a specific page through Claude even if classifier says it's simple.
# Format: {"NB01": [5, 6, 7], "NB02": [12]}
# Useful for retrying a page where Gemini mangled the layout.
FORCE_CLAUDE_PAGES: dict[str, list[int]] = {}

# ---------- Concurrency ----------
MAX_CONCURRENT_REQUESTS = 4

# ---------- Cost cap ----------
MAX_BUDGET_USD = 50.0
