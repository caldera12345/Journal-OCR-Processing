"""
Claude Opus 4.7 client for transcribing complex spatial-layout pages.

Used as a second-pass engine when the Gemini complexity classifier flags
a page as COMPLEX (family trees, marginalia, multi-column with curly braces,
circled annotations, etc.).

Returns HTML output that Pandoc can convert to .docx with proper tables,
preserving spatial structure that Markdown can't represent.
"""

from __future__ import annotations
from pathlib import Path
import base64
import time

import anthropic

import image_utils


COMPLEX_PAGE_PROMPT = """\
Goal: OCR this handwritten journal page into Pandoc-flavored Markdown
that preserves the SPATIAL LAYOUT of the original. Linear flowing text
loses too much information on this kind of page (family trees,
marginalia, curly-brace groupings, circled annotations, multi-column
relationships).

Output contract:
- Return ONLY Pandoc Markdown — no preamble, no code fences, no commentary.
- Use `## Section Heading` for major sections within the page (one section
  per natural break in the journal — e.g., "Mother's Mom — Mary Frishman
  Krock" or "On Mom's Mother's side").
- For each section, build a 3-column PIPE TABLE with this exact header
  pattern (keep the header row blank — we want a borderless layout table,
  not a data table with column titles):

  | | | |
  |---|---|---|
  | *left margin note*  | Main content of this row.  | Right margin / date |
  | *another note*      | Another line of main text. |                     |

  CRITICAL: each table row MUST be on a SINGLE LINE in your Markdown
  output. Do NOT wrap row content across multiple lines — Pandoc will
  insert a visible line break inside the Word cell if you do. Word will
  wrap the cell visually on its own when the document is opened.

- Each "row" of the table corresponds to ONE conceptual line in the
  handwritten page (one person, one event, one annotation). If a person
  in the journal has a long description like "Jack — married Theodora,
  had 1 daughter, Arlene; Arlene married Pete Macedo (Carlyle Group)",
  ALL of that goes in one cell on one row.

- Use ordinary paragraphs only when the content is plain prose with no
  spatial structure to preserve.

Fidelity rules:
1. Do NOT silently correct spelling. Preserve original spellings of
   names exactly as written ("Krochmaul", "Eloine", "Pavillion", etc.).
2. Strikethroughs in the handwriting → use ~~strikethrough~~ Markdown.
3. Circled annotations → render as *[bracketed italic text]* inline,
   placed next to the item they annotate. Example: "*[died of old age]*
   Max — married Yetta..."
4. Curly-brace groupings → indicate with the Unicode characters ⎡ ⎢ ⎣
   placed at the start of the main-column text on each grouped row, OR
   note the grouping inline at the end of the relevant cell.
5. Hierarchical indentation in the main column → use leading bullet
   characters and spaces ("  • sub-item") inside the cell content.
6. Underlined text → use *italic* (or **bold** if emphatic) since
   Markdown has no underline.
7. Superscript ordinals (1ˢᵗ, 2ⁿᵈ) → use Pandoc syntax: 1^st^, 2^nd^.
8. Side notes / arrows in margins → put them in the appropriate margin
   column (left or right) of the table, in *italics*.
9. Right-aligned dates next to left-aligned names → put the name in the
   main column, the date in the right margin column, on the same row.
10. For words you cannot read with high confidence, wrap in [brackets].
    For completely illegible, use [illegible].
11. If a date appears as a SECTION HEADER in the original layout (on
    its own line, marking the start of a passage), render it as a
    Markdown heading: `### 4.16.07`. If the same date appears mid-
    sentence in prose, leave it inline.
12. If the page is genuinely blank (despite being classified as
    complex), output exactly: `[BLANK PAGE]`

Reading order: where ambiguous, follow content/meaning rather than
strict geometry.

If you receive context about previously-encountered proper nouns
in this conversation, USE that context to disambiguate ambiguous
handwriting — but do not invent names not visible.

Begin Markdown output now.
"""


def transcribe_complex_page(
    client: anthropic.Anthropic,
    image_path: Path,
    *,
    model: str = "claude-opus-4-7",
    long_edge_px: int = 2576,
    jpeg_quality: int = 92,
    proper_nouns_context: list[str] | None = None,
    max_attempts: int = 3,
) -> tuple[str, dict]:
    """
    Send a complex page to Claude for HTML transcription.

    Args:
        proper_nouns_context: List of proper nouns (names, places) seen on
            earlier pages of the same notebook, to help Claude resolve
            ambiguous spellings consistently.

    Returns:
        (html_string, usage_dict)
    """
    jpeg_bytes, _ = image_utils.prepare_for_api(
        image_path, long_edge_px=long_edge_px, quality=jpeg_quality
    )
    image_b64 = base64.standard_b64encode(jpeg_bytes).decode("ascii")

    # Build prompt with optional context
    prompt = COMPLEX_PAGE_PROMPT
    if proper_nouns_context:
        # Cap at 80 most-recently-seen names to keep token count down
        names = ", ".join(proper_nouns_context[-80:])
        prompt += (
            f"\n\nContext from earlier pages in this same notebook — "
            f"these proper nouns have already appeared and may recur "
            f"(use this to disambiguate similar handwriting, do not "
            f"invent names not visible on the page):\n{names}\n"
        )

    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            resp = client.messages.create(
                model=model,
                max_tokens=4096,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": image_b64,
                                },
                            },
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
            )

            html = ""
            if resp.content:
                for block in resp.content:
                    if hasattr(block, "text"):
                        html += block.text

            html = html.strip()

            # Strip markdown fences if Claude wrapped its output
            if html.startswith("```"):
                # remove first fence line
                if "\n" in html:
                    html = html.split("\n", 1)[1]
                if html.endswith("```"):
                    html = html.rsplit("```", 1)[0]
                html = html.strip()

            usage = {
                "input_tokens": resp.usage.input_tokens if resp.usage else 0,
                "output_tokens": resp.usage.output_tokens if resp.usage else 0,
            }
            return html, usage
        except Exception as e:
            last_exc = e
            if attempt < max_attempts - 1:
                print(f"   ! Claude transient error ({type(e).__name__}); retrying...")
                time.sleep(4 * (attempt + 1))

    raise last_exc  # type: ignore


def extract_proper_nouns(html_or_markdown: str, max_per_page: int = 30) -> list[str]:
    """
    Cheap heuristic to harvest likely proper-noun names from a transcription
    so we can pass them to subsequent Claude calls as context.

    We look for capitalized words that aren't sentence-starters or common
    English. Not perfect, but gets ~80% of names without an LLM call.
    """
    import re

    # Strip HTML tags
    text = re.sub(r"<[^>]+>", " ", html_or_markdown)
    # Strip Markdown formatting
    text = re.sub(r"[\*\#\~\`\[\]]", " ", text)

    # Words 2+ chars, capitalized first letter, that aren't all-caps
    candidates = re.findall(r"\b[A-Z][a-zA-Z'\-]{2,}\b", text)

    # Common English words to filter out
    stop = {
        "The", "And", "But", "Or", "If", "Then", "When", "Where", "Why", "How",
        "What", "Who", "Whose", "Which", "This", "That", "These", "Those",
        "January", "February", "March", "April", "May", "June", "July",
        "August", "September", "October", "November", "December",
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
        "Sunday", "Page", "Figure", "Table", "Chapter", "Section",
        "Mom", "Dad", "Mother", "Father", "Sister", "Brother", "Aunt", "Uncle",
        "Mr", "Mrs", "Ms", "Dr",
        "I", "We", "She", "He", "They", "You", "It",
    }
    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        if c in stop or c in seen:
            continue
        seen.add(c)
        out.append(c)
        if len(out) >= max_per_page:
            break
    return out
