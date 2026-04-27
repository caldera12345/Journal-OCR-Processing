"""
Gemini API wrappers for transcription and figure detection.

Two calls per page:
  1. transcribe_page — returns Markdown with [[FIGURE_PLACEHOLDER]] tokens
  2. detect_figures — returns structured JSON with bboxes
"""

from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
import json
import time

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

import image_utils


# ---------- Pydantic schemas for figure detection ----------

class Figure(BaseModel):
    figure_id: str = Field(description="Sequential id, e.g. 'figure_01'")
    box_2d: list[int] = Field(
        description="[y_min, x_min, y_max, x_max] normalized 0-1000",
        min_length=4, max_length=4,
    )
    caption: str = Field(
        description="Short description of what the drawing depicts (one sentence)"
    )
    kind: Literal["drawing", "diagram", "doodle", "map", "chart", "other"]
    narrative_context: str = Field(
        description=(
            "A short verbatim quote (≤8 words) from the nearest handwritten "
            "text indicating where in the narrative this figure logically belongs. "
            "Use empty string if no nearby text."
        )
    )


class PageFigures(BaseModel):
    figures: list[Figure] = Field(default_factory=list)


# ---------- Prompts ----------

TRANSCRIPTION_PROMPT = """\
Your task is to accurately transcribe this handwritten journal page,
minimizing the Character Error Rate and Word Error Rate. Work
character by character, word by word, line by line, transcribing the
text exactly as it appears on the page.

To maintain authenticity, retain spelling errors, grammar, syntax,
capitalization, and punctuation as well as line breaks.

Transcribe all the text on the page including headers, footers,
marginalia, insertions, rotated text (text written sideways or
upside-down), and page numbers. If insertions, marginalia, or rotated
margin text are present, weave them inline at the logical point in
the narrative where the author appears to intend them. Mark such
woven-in text with HTML comments so the original boundary is
recoverable but the text reads naturally:

  Some narrative sentence here. <!-- margin note --> The actual
  margin text here. <!-- /margin note --> Continuation of narrative.

DATES IN THE LAYOUT:
If a date appears as a SECTION HEADER in the original layout — that
is, on its own line at the top of the page or top of a section, with
content following it — render it as a Markdown heading on its own
line:

  ### 4.16.07

If the same date appears mid-sentence in flowing prose, leave it
inline as ordinary text:

  I went to the doctor on 4.16.07 because of my knee.

Markers that suggest "date is a header": date is alone on its line,
appears at the top of a passage, may be followed by descriptive
phrasing like "w/ Mom" or "Occured" or "written", may be larger or
underlined in the handwriting. When ambiguous, prefer inline over
heading — only promote dates that clearly function as section
markers in the original layout.

BLANK PAGES:
If the page is genuinely blank (no handwritten content, no printed
content beyond the lined paper itself), output exactly this single
line and nothing else:

  [BLANK PAGE]

Don't use [BLANK PAGE] for pages with even a small amount of
content — just transcribe what's there.

When the page contains a hand-drawn figure, sketch, diagram, doodle,
or map, insert a placeholder at its logical narrative position:

  [[FIGURE_PLACEHOLDER]]

Do NOT describe the figure inline; that is handled by a separate pass.

For words you cannot read with high confidence, place your best guess
in single brackets like [maybe-this]. For completely illegible words,
use [illegible]. For crossed-out words, use ~~strikethrough~~ syntax.
For underlined words, use *italics* (Markdown).

Output GitHub-Flavored Markdown only. No preamble, no code fences,
no "Transcription:" prefix. Begin the output directly with the page's
text content.
"""


FIGURE_DETECTION_PROMPT = """\
Detect deliberate informational drawings on this handwritten journal
page. The threshold for inclusion is HIGH — most pages will have zero
figures. When in doubt, omit.

INCLUDE (return as a figure):
- A hand-drawn map, floor plan, or diagram of a place
- A drawing of a face, person, animal, or object that the writer
  clearly meant as artwork or illustration
- A schematic, flow chart, or annotated diagram
- A graph, plot, or chart with axes
- A drawing referenced by adjacent text (e.g. "see diagram below"
  or "as drawn here")
- A multi-element sketch where the spatial arrangement carries
  meaning the words don't already capture

EXCLUDE (do not return as a figure):
- Stars, asterisks, hearts, smiley faces, dingbats, or other small
  decorative pen marks next to text
- Underlines, including looped or wavy underlines
- Boxes, circles, or brackets drawn around words for emphasis
- Strikethroughs or crossed-out text
- Arrows that connect text items (these are layout, not drawings)
- Ink blots, smudges, doodles in margins, idle pen scribbles
- Bullet point markers, numbered list markers
- Page numbers, dates, or signatures
- Single curved or zigzag lines with no clear subject
- A "doodle" that has no recognizable subject — if you can't describe
  what it depicts in concrete words, it doesn't qualify

For each figure that passes the threshold, return:
- figure_id: 'figure_01', 'figure_02', ... in reading order
- box_2d: [y_min, x_min, y_max, x_max] normalized 0-1000, top-left origin
- caption: one sentence describing what the drawing concretely depicts.
  If you can only say "a small mark" or "abstract scribble," REMOVE
  this entry — it doesn't qualify.
- kind: drawing | diagram | map | chart | doodle | other
  Use 'doodle' for items that are borderline — they will be filtered
  out unless the user enables decorative figures.
- narrative_context: a short verbatim quote (≤8 words) from the
  nearest handwritten text. Empty string if there's no nearby text.

If there are no figures meeting the threshold, return {"figures": []}.

Calibration examples:
- A star drawn next to a phone number → EXCLUDE (decorative)
- A small face drawn in the margin with no caption → INCLUDE if it
  has clear features (eyes, nose, mouth); EXCLUDE if it's just a
  squiggle that vaguely suggests a face
- A hand-drawn map of a building or location → INCLUDE
- A check mark or arrow next to a list item → EXCLUDE
- A diagram with multiple labeled parts → INCLUDE
- A wavy line under an underlined word → EXCLUDE
"""


# ---------- API wrappers ----------

@dataclass
class PageResult:
    markdown: str
    figures: list[Figure]
    source_size: tuple[int, int]  # (width, height) of the source image
    transcription_tokens: dict = field(default_factory=dict)
    figure_tokens: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _build_client(api_key: str) -> genai.Client:
    return genai.Client(api_key=api_key)


def _retry(fn, *, max_attempts: int = 3, base_delay: float = 4.0):
    """Simple exponential backoff for transient API errors."""
    last_exc = None
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as e:
            last_exc = e
            msg = str(e).lower()
            # Don't retry permanent errors
            if any(k in msg for k in ("api key", "permission", "not found",
                                       "invalid", "unauthorized", "quota exceeded")):
                raise
            if attempt < max_attempts - 1:
                delay = base_delay * (2 ** attempt)
                print(f"   ! transient error ({type(e).__name__}); "
                      f"retrying in {delay:.0f}s...")
                time.sleep(delay)
    raise last_exc  # type: ignore


def transcribe_page(
    client: genai.Client,
    image_path: Path,
    *,
    model: str,
    fallback_model: str | None = None,
    long_edge_px: int = 1568,
    jpeg_quality: int = 92,
    temperature: float = 0.0,
    thinking_budget: int = 128,
) -> tuple[str, tuple[int, int], dict]:
    """
    Transcribe one journal page. Returns (markdown, (orig_w, orig_h), token_usage).
    """
    jpeg_bytes, source_size = image_utils.prepare_for_api(
        image_path, long_edge_px=long_edge_px, quality=jpeg_quality
    )

    contents = [
        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
        TRANSCRIPTION_PROMPT,
    ]

    cfg = types.GenerateContentConfig(
        temperature=temperature,
        thinking_config=types.ThinkingConfig(thinking_budget=thinking_budget),
    )

    def _call(model_name):
        return client.models.generate_content(
            model=model_name, contents=contents, config=cfg
        )

    try:
        resp = _retry(lambda: _call(model))
    except Exception as e:
        if fallback_model and fallback_model != model:
            print(f"   ! primary model {model} failed ({e}); falling back to {fallback_model}")
            resp = _retry(lambda: _call(fallback_model))
        else:
            raise

    markdown = (resp.text or "").strip()
    usage = {}
    if resp.usage_metadata:
        usage = {
            "prompt_tokens": resp.usage_metadata.prompt_token_count or 0,
            "output_tokens": resp.usage_metadata.candidates_token_count or 0,
        }
    return markdown, source_size, usage


def detect_figures(
    client: genai.Client,
    image_path: Path,
    *,
    model: str,
    fallback_model: str | None = None,
    long_edge_px: int = 1568,
    jpeg_quality: int = 92,
    temperature: float = 0.0,
) -> tuple[list[Figure], dict]:
    """
    Detect figures on one page. Returns (figures, token_usage).
    """
    jpeg_bytes, _ = image_utils.prepare_for_api(
        image_path, long_edge_px=long_edge_px, quality=jpeg_quality
    )

    contents = [
        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
        FIGURE_DETECTION_PROMPT,
    ]

    cfg = types.GenerateContentConfig(
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=PageFigures,
        thinking_config=types.ThinkingConfig(thinking_budget=512),
    )

    def _call(model_name):
        return client.models.generate_content(
            model=model_name, contents=contents, config=cfg
        )

    try:
        resp = _retry(lambda: _call(model))
    except Exception:
        if fallback_model and fallback_model != model:
            resp = _retry(lambda: _call(fallback_model))
        else:
            raise

    # Parse the structured output
    figures: list[Figure] = []
    try:
        parsed = resp.parsed
        if parsed is not None:
            figures = list(parsed.figures)
        else:
            data = json.loads(resp.text or "{}")
            figures = [Figure(**f) for f in data.get("figures", [])]
    except Exception as e:
        print(f"   ! failed to parse figure detection response: {e}")
        figures = []

    usage = {}
    if resp.usage_metadata:
        usage = {
            "prompt_tokens": resp.usage_metadata.prompt_token_count or 0,
            "output_tokens": resp.usage_metadata.candidates_token_count or 0,
        }
    return figures, usage


# ---------- Complexity classifier ----------

class ComplexityVerdict(BaseModel):
    is_complex: bool = Field(
        description=(
            "True if the page has spatial layout that linear text would lose: "
            "family trees, hierarchical lists with curly braces, circled "
            "annotations, marginalia in left/right margins, arrows connecting "
            "items, multi-column tables-without-rules, or any other 2D structure. "
            "False for ordinary linear prose, even if handwritten."
        )
    )
    reason: str = Field(
        description="One short phrase explaining why (≤10 words).",
        max_length=120,
    )


CLASSIFIER_PROMPT = """\
Classify this handwritten journal page as either SIMPLE or COMPLEX
based on spatial layout (not handwriting difficulty).

COMPLEX = the page has 2D spatial structure that linear text would lose:
  - Family tree, genealogy, or organizational chart
  - Curly braces { joining multiple items as a group
  - Circled or boxed annotations attached to specific items
  - Marginalia in BOTH the left margin AND the main column
  - Arrows connecting items across the page
  - Multi-column lists where columns are related (not just two pages)
  - Hierarchical indentation (>= 3 levels deep)
  - Items deliberately right-aligned next to left-aligned items on same line

SIMPLE = ordinary prose or simple lists, even if handwritten cursive:
  - Paragraphs of journal text
  - A single numbered or bulleted list
  - A 2-column layout where the columns are independent (left page, right page)
  - A single small drawing or doodle on an otherwise text page

Respond with the structured verdict.
"""


def classify_page_complexity(
    client: genai.Client,
    image_path: Path,
    *,
    model: str,
    fallback_model: str | None = None,
    long_edge_px: int = 1024,  # smaller image = cheaper, classifier doesn't need detail
    jpeg_quality: int = 85,
) -> tuple[ComplexityVerdict, dict]:
    """
    Cheap classification call. Returns the verdict plus token usage.
    """
    jpeg_bytes, _ = image_utils.prepare_for_api(
        image_path, long_edge_px=long_edge_px, quality=jpeg_quality
    )

    contents = [
        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
        CLASSIFIER_PROMPT,
    ]

    cfg = types.GenerateContentConfig(
        temperature=0.0,
        response_mime_type="application/json",
        response_schema=ComplexityVerdict,
        thinking_config=types.ThinkingConfig(thinking_budget=256),
    )

    def _call(model_name):
        return client.models.generate_content(
            model=model_name, contents=contents, config=cfg
        )

    try:
        resp = _retry(lambda: _call(model))
    except Exception:
        if fallback_model and fallback_model != model:
            resp = _retry(lambda: _call(fallback_model))
        else:
            raise

    try:
        verdict = resp.parsed
        if verdict is None:
            data = json.loads(resp.text or "{}")
            verdict = ComplexityVerdict(**data)
    except Exception as e:
        print(f"   ! classifier parse failed: {e}; defaulting to SIMPLE")
        verdict = ComplexityVerdict(is_complex=False, reason="parse failed; default")

    usage = {}
    if resp.usage_metadata:
        usage = {
            "prompt_tokens": resp.usage_metadata.prompt_token_count or 0,
            "output_tokens": resp.usage_metadata.candidates_token_count or 0,
        }
    return verdict, usage
