"""
Markdown assembly: take per-page transcriptions + figure metadata
and produce one Markdown document per notebook, ready for Pandoc.
"""

from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass
import re

from gemini_client import Figure


PLACEHOLDER_RE = re.compile(r"\[\[FIGURE_PLACEHOLDER\]\]")


@dataclass
class PageData:
    """Everything we know about a single transcribed page."""
    page_number: int
    source_image: Path
    markdown: str  # Markdown (gemini) OR HTML (claude). See `engine` field.
    figures: list[Figure]
    figure_crop_paths: list[Path]  # parallel to figures
    figure_captions: list[str]  # parallel; copy of figure.caption
    engine: str = "gemini"  # "gemini" -> markdown content, "claude" -> html content
    complexity_reason: str = ""  # short note explaining why claude was used


def weave_figures_into_markdown(page: PageData, figures_subdir: str = "figures") -> str:
    """
    Replace [[FIGURE_PLACEHOLDER]] tokens in the markdown with actual
    Pandoc-style image references.

    If the count doesn't match, we do our best:
      - More placeholders than figures: leave excess placeholders as-is (visible in output)
      - More figures than placeholders: append leftover figures at end of page
    """
    markdown = page.markdown
    placeholders = list(PLACEHOLDER_RE.finditer(markdown))

    # Build the markdown image syntax for each figure.
    # Pandoc's "implicit_figures" extension turns an image-only paragraph
    # into a numbered figure with caption.
    figure_md_blocks = []
    for crop_path, caption in zip(page.figure_crop_paths, page.figure_captions):
        rel = f"{figures_subdir}/{crop_path.name}"
        # Surround with blank lines so Pandoc treats it as standalone paragraph
        block = f'\n\n![{caption}]({rel}){{width="4in"}}\n\n'
        figure_md_blocks.append(block)

    # Replace placeholders one-by-one
    n_replace = min(len(placeholders), len(figure_md_blocks))
    if n_replace > 0:
        # Replace from the end so earlier offsets don't shift
        for i in range(n_replace - 1, -1, -1):
            m = placeholders[i]
            markdown = markdown[: m.start()] + figure_md_blocks[i] + markdown[m.end() :]

    # Append any leftover figures
    if len(figure_md_blocks) > n_replace:
        markdown = markdown.rstrip() + "\n\n"
        for block in figure_md_blocks[n_replace:]:
            markdown += block

    # Strip any unmatched placeholders (rare; means transcription said figure but
    # detection found nothing) — leave a visible note
    markdown = PLACEHOLDER_RE.sub("*[figure not detected]*", markdown)

    return markdown


def assemble_notebook_markdown(
    notebook_name: str,
    pages: list[PageData],
    figures_subdir: str = "figures",
) -> str:
    """
    Combine all pages of one notebook into a single Markdown document
    with page headings and woven-in figures.

    Pages from Gemini contain Markdown content; pages from Claude contain
    HTML content. Pandoc's `markdown+raw_html` extension passes raw HTML
    blocks through unchanged, so HTML pages are wrapped in a transparent
    raw-HTML block.
    """
    chunks = [f"# {notebook_name}\n\n"]
    for page in sorted(pages, key=lambda p: p.page_number):
        chunks.append(f"## Page {page.page_number}\n\n")
        if page.engine == "claude":
            # HTML content — emit as-is. Pandoc's raw_html extension passes
            # it straight through into the .docx with proper table rendering.
            if page.complexity_reason:
                chunks.append(
                    f"<p><em>[Complex layout — preserved via spatial "
                    f"transcription. Reason: {page.complexity_reason}]</em></p>\n\n"
                )
            chunks.append(page.markdown.strip())
            # Append any figure crops (Claude pages still went through figure detection)
            for crop_path, caption in zip(page.figure_crop_paths, page.figure_captions):
                rel = f"{figures_subdir}/{crop_path.name}"
                chunks.append(f'\n\n![{caption}]({rel}){{width="4in"}}\n\n')
        else:
            woven = weave_figures_into_markdown(page, figures_subdir=figures_subdir)
            chunks.append(woven.strip())
        chunks.append("\n\n---\n\n")  # page divider
    return "".join(chunks)


# ---------- Prose mode (continuous archival format) ----------

# Markers used by the per-page transcription prompts to signal blank pages
_BLANK_MARKERS = ("[BLANK PAGE]", "[blank page]", "This page is blank.",
                  "this page is blank")

# Pattern for the "[Complex layout — preserved via spatial transcription...]"
# boilerplate that the per-page version injects. We drop this in prose mode.
_COMPLEX_LAYOUT_RE = re.compile(
    r'(?:<p>)?(?:<em>)?\s*\[Complex layout[^\]]*\]\s*(?:</em>)?(?:</p>)?\s*',
    re.IGNORECASE,
)


def _is_blank_page(content: str) -> bool:
    """Decide whether a page should be omitted from the prose-mode doc."""
    if not content:
        return True
    stripped = content.strip()
    if not stripped:
        return True
    # Honor explicit blank markers from the transcription prompt
    if any(m in stripped for m in _BLANK_MARKERS):
        # Make sure that's basically all the page contains
        # (not "the rest of this page is blank" mid-paragraph)
        if len(stripped) < 60:
            return True
    # Catch-all: very short pages that survived prompt drift
    # Strip HTML/markdown decoration to count actual content
    plain = re.sub(r"<[^>]+>", "", stripped)
    plain = re.sub(r"[#*_~`\[\]()|+\-]", "", plain)
    plain = plain.strip()
    if len(plain) < 5:
        return True
    return False


def _strip_complex_layout_note(content: str) -> str:
    """Remove the '[Complex layout — preserved...]' boilerplate."""
    return _COMPLEX_LAYOUT_RE.sub("", content, count=1).lstrip()


def _inject_page_marker(content: str, page_number: int) -> str:
    """
    Insert a small inline `[p.N]` marker at the start of the page's
    first prose content. We use HTML so we can style it small/italic/gray;
    Pandoc passes it through with raw_html.

    If the page begins with one or more headings, the marker goes after
    the headings (not between them) so heading hierarchy is preserved.
    """
    marker = (
        f'<span style="font-size:8pt; color:#888888;">'
        f'<em>[p.{page_number}]</em></span> '
    )
    lines = content.lstrip().split("\n")
    # Walk past all leading headings and blank lines
    insert_idx = 0
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            insert_idx = i + 1
            continue
        # First non-blank, non-heading line — this is where the marker goes
        insert_idx = i
        break
    else:
        # All lines were headings/blank — append marker on a new line at end
        return "\n".join(lines) + "\n\n" + marker

    # Insert marker at the start of the chosen line
    lines[insert_idx] = marker + lines[insert_idx].lstrip()
    return "\n".join(lines)


def assemble_notebook_prose(
    notebook_name: str,
    pages: list[PageData],
    figures_subdir: str = "figures",
) -> str:
    """
    Build the prose-mode Markdown for a notebook:
      - drop genuinely blank pages
      - drop the [Complex layout — preserved...] note
      - flow continuous prose with horizontal rules between pages
      - inline `[p.N]` markers at the start of each page's content
      - figure callouts inline (the implicit_figures extension renders
        the embedded image with a caption)
    """
    chunks = [f"# {notebook_name}\n\n"]
    pages_in_order = sorted(pages, key=lambda p: p.page_number)
    first_kept = True
    for page in pages_in_order:
        # Get the raw content (Markdown for gemini, Markdown-with-grid-tables
        # for claude — both are markdown now)
        if page.engine == "claude":
            content = page.markdown
        else:
            content = weave_figures_into_markdown(
                page, figures_subdir=figures_subdir
            )

        # Strip pipeline-internal boilerplate
        content = _strip_complex_layout_note(content)

        # Skip blank pages entirely
        if _is_blank_page(content):
            continue

        # Add page divider before this page (except the very first kept page)
        if not first_kept:
            chunks.append("\n\n---\n\n")
        first_kept = False

        # Prepend the [p.N] marker
        content = _inject_page_marker(content, page.page_number)
        chunks.append(content.rstrip())

    chunks.append("\n")
    return "".join(chunks)


def render_markdown_to_docx(
    markdown_path: Path,
    output_docx_path: Path,
    resource_paths: list[Path],
) -> None:
    """
    Run Pandoc to convert the assembled Markdown into a Word document.
    """
    import subprocess
    import os

    # Pandoc uses ; on Windows, : on Unix for resource-path separators
    sep = ";" if os.name == "nt" else ":"
    resource_path = sep.join(str(p) for p in resource_paths)

    cmd = [
        "pandoc",
        str(markdown_path),
        "--from=markdown+implicit_figures+raw_html+grid_tables",
        "--to=docx",
        f"--resource-path={resource_path}",
        "--output", str(output_docx_path),
    ]
    print(f"   pandoc → {output_docx_path.name}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"   ! pandoc error: {result.stderr}")
        raise RuntimeError(f"pandoc failed: {result.stderr}")
