#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["screenplain==0.12.0", "pypdf==7.4.2"]
# ///
"""Check a UTF-8 Fountain draft and optionally export a new PDF or Final Draft file."""

import argparse
import io
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from pypdf import PdfReader
from screenplain import types
from screenplain.export import fdx, pdf
from screenplain.parsers.fountain import parse


def elements(script):
    """The visible paragraphs in reading order, without Fountain markup."""
    for part in script:
        if isinstance(part, types.DualDialog):
            yield from elements((part.left, part.right))
        elif isinstance(part, types.Dialog):
            yield "Character", str(part.character)
            for aside, line in part.blocks:
                yield ("Parenthetical" if aside else "Dialogue"), str(line)
        elif isinstance(part, types.Slug):
            yield "Scene Heading", str(part.line)
        elif isinstance(part, types.Transition):
            yield "Transition", str(part.line)
        elif isinstance(part, types.Action):
            yield "Action", "\n".join(map(str, part.lines))


def read_draft(source, scenes=None, lines=(), headings=()):
    if re.search(r"(?m)^\s*(?:```|~~~)", source):
        raise ValueError("Remove Markdown fences from the Fountain source")
    script = parse(io.StringIO(source))
    parts = list(elements(script))
    if not parts:
        raise ValueError("No script content to export")
    actual = [text for kind, text in parts if kind == "Scene Heading"]
    if scenes is not None and len(actual) != scenes:
        raise ValueError(f"Expected {scenes} scene headings, found {len(actual)}")
    if headings and list(headings) != actual:
        raise ValueError("Scene headings differ from the requested sequence")
    if (headings or scenes) and parts[-1][0] == "Scene Heading":
        raise ValueError("Last scene heading has no action or dialogue")
    speaker = None
    dialogue = []
    for kind, text in parts:
        if kind == "Character":
            speaker = text
        if kind == "Dialogue":
            dialogue.append((speaker, text))
    for index, pair in enumerate(lines, 1):
        try:
            dialogue.remove(tuple(pair))
        except ValueError:
            raise ValueError(
                f"Missing or altered speaker and dialogue pair {index}"
            ) from None
    return script


def export_fdx(script):
    # Screenplain omits these from the FDX writer.
    if script.title_page or any(
        isinstance(p, types.PageBreak) or (isinstance(p, types.Slug) and p.scene_number)
        for p in script
    ):
        raise ValueError(
            "Screenplain drops title pages, forced page breaks and scene numbers from FDX. "
            "Use a production editor to preserve them."
        )
    out = io.StringIO()
    fdx.to_fdx(script, out)
    data = out.getvalue().encode()
    doc = ET.fromstring(data)
    # Adjacent styled runs have XML indentation between them. Only Text
    # content is screenplay text, including intentional line breaks.
    paragraphs = [
        (p.get("Type"), "".join(t.text or "" for t in p.findall("Text")))
        for p in doc.findall("./Content//Paragraph[@Type]")
    ]
    if paragraphs != list(elements(script)):
        raise ValueError("FDX text or paragraph types differ from the Fountain draft")
    return data


def export_pdf(script, max_pages=None):
    out = io.BytesIO()
    pdf.to_pdf(script, out)
    pages = [page.extract_text() for page in PdfReader(out).pages]
    if max_pages is not None and len(pages) > max_pages:
        raise ValueError(f"PDF has {len(pages)} pages, limit is {max_pages}")

    # Screenplain writes the cover in a fixed order, then numbers body pages from 2.
    fields = (
        "Title",
        "Credit",
        "Author",
        "Authors",
        "Source",
        "Draft date",
        "Contact",
        "Copyright",
    )
    expected = [str(s) for field in fields for s in script.get_rich_attribute(field)]
    body_start = int(bool(expected))
    for i in range(body_start + 1, len(pages)):
        pages[i] = pages[i].removeprefix(f"{i + 1 - body_start}.\n")
    if not pages or any(not text.strip() for text in pages):
        raise ValueError("Empty PDF or blank rendered page")
    for part in script:
        expected.extend(text for _, text in elements([part]))
        if isinstance(part, types.Slug) and part.scene_number:
            # PDF extraction places the margin numbers just after the heading.
            expected[-1] += f"{part.scene_number} {part.scene_number}"
    if " ".join(pages).split() != " ".join(expected).split():
        raise ValueError(
            "PDF text differs from the draft. Check glyphs and line breaks."
        )
    return out.getvalue(), len(pages)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Example: uv run scripts/screenplay.py draft.fountain draft.pdf "
        "--scenes 2 --line 'SAM (O.S.)' 'Hello?' --max-pages 1",
    )
    parser.add_argument("draft", help="Path to Fountain source, or - for stdin")
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        help="New .pdf or .fdx file. Omit to check only.",
    )
    parser.add_argument("--scenes", type=int, help="Require this many scene headings")
    parser.add_argument(
        "--heading",
        action="append",
        default=[],
        help="Repeat to require the complete sequence of scene headings.",
    )
    parser.add_argument(
        "--line",
        nargs=2,
        action="append",
        default=[],
        metavar=("CUE", "DIALOGUE"),
        help="Require an exact cue and spoken line. Repeatable.",
    )
    parser.add_argument("--max-pages", type=int, help="PDF page limit, including cover")
    args = parser.parse_args()
    try:
        source = (
            sys.stdin.buffer.read()
            if args.draft == "-"
            else Path(args.draft).read_bytes()
        )
        draft = read_draft(
            source.decode("utf-8-sig"), args.scenes, args.line, args.heading
        )
        if args.output is None:
            if args.max_pages is not None:
                parser.error("Specify a PDF output for --max-pages")
            print("Checked Fountain draft")
            return
        kind = args.output.suffix.lower()
        if kind == ".pdf":
            data, count = export_pdf(draft, args.max_pages)
            detail = f"{count} PDF page(s)"
        elif kind == ".fdx" and args.max_pages is None:
            data = export_fdx(draft)
            detail = "FDX paragraphs"
        else:
            parser.error("Use .fdx or .pdf output and specify --max-pages only for PDF")
        with args.output.open("xb") as stream:
            stream.write(data)
        print(f"Checked {detail} and wrote {args.output}")
    except (ValueError, OSError, ET.ParseError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
