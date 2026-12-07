#!/usr/bin/env python3
"""Build one self contained HTML file from a template.

    build.py TEMPLATE OUT               a whole page
    build.py --artifact TEMPLATE OUT    the same page without its document skeleton, for the Artifact tool
    build.py --css OUT                  the stylesheet alone, fonts inside, for an app that serves its own CSS
    build.py --draw DRAWING.py OUT      one drawing on a bare page, to look at while drawing it

Placeholders are replaced in place. PATH is relative to the file that holds the placeholder.

    {{kit:style.css}}    a text file from this kit, its own placeholders filled (JS files are escaped like {{js:PATH}})
    {{kit:dot-motion.js}} deterministic dot-matrix motion primitives custom elements from this kit
    {{css:PATH}}         a stylesheet of your own, its own placeholders filled
    {{js:PATH}}          a script
    {{img:PATH}}         an image, as a data URI for src="..."
    {{svg:PATH}}         an SVG file, inline
    {{draw:PATH}}        the SVG a drawing script prints; {{draw:PATH#ARG}} runs it with ARG
    {{font:NAME}}        a font from kit/fonts, as base64
    {{fact:NAME}}        a figure read from the kit as it stands: token-NAME (a color's hex), contrast-NAME
                         (its ratio to ground, as "6.95 to 1"), bytes-FILE or bytes-fonts (sizes in
                         kit/fonts), kb-fonts (the fonts as base64 text, in KB)

Anything else in double braces is left alone, so a template can keep slots for another tool to fill.
To show a placeholder as text on a page, write its first brace as &#123;.
"""
import base64
import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import facts
from tokens import tokens

KIT = Path(__file__).resolve().parent
KINDS = "kit|css|js|img|svg|draw|font|fact"
PLACE = re.compile(r"\{\{(" + KINDS + r"):([^{}\s]+)\}\}")
LOOSE = re.compile(r"\{\{\s*(?:" + KINDS + r")\s*:[^{}]*\}\}")
MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".gif": "image/gif", ".svg": "image/svg+xml", ".avif": "image/avif",
}
BARE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Drawing</title>
<style>{{kit:style.css}}</style>
</head>
<body>
<div class="wrap">
<div class="mock" style="margin-top:24px"><!--drawing--></div>
</div>
</body>
</html>
"""


def fail(msg):
    raise SystemExit(f"build: {msg}")


def read(path, src, what):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"{src}: {what}: no file at {path}")
    except (OSError, UnicodeDecodeError) as error:
        fail(f"{src}: {what}: cannot read {path} as utf-8 text: {error}")


def b64(path, src, what):
    try:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    except FileNotFoundError:
        fail(f"{src}: {what}: no file at {path}")
    except OSError as error:
        fail(f"{src}: {what}: cannot read {path}: {error}")


def draw(path, arg, src="--draw"):
    if not path.is_file():
        fail(f"{src}: no drawing script at {path}")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(KIT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # importing draw.py must not leave a __pycache__ in the kit
    run = subprocess.run([sys.executable, str(path)] + ([arg] if arg else []),
                         cwd=str(path.parent), env=env, capture_output=True, text=True)
    if run.returncode != 0:
        fail(f"{path} stopped with an error:\n{run.stderr.strip()}")
    svg = run.stdout.strip()
    contract = f"{path} must print one well-formed <svg> element"
    if not re.match(r"<svg(?=[\s/>])", svg) or not re.search(r"(?:</svg\s*>|/>)$", svg):
        fail(f"{contract}; it printed: {svg[:80]!r}")
    try:
        root = ElementTree.fromstring(svg)
    except ElementTree.ParseError as error:
        fail(f"{contract}: {error}")
    if root.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
        fail(f"{contract} in the SVG namespace or without a namespace")
    return svg


def fact(name, src, what):
    kind, _, arg = name.partition("-")
    page = tokens()
    try:
        if kind == "token":
            return page[arg]
        if kind == "contrast":
            return f"{facts.contrast(arg)} to 1"
        if kind == "bytes":
            return facts.fonts_bytes() if arg == "fonts" else facts.font_bytes(arg)
        if kind == "kb" and arg == "fonts":
            return facts.fonts_as_text_kb()
    except (KeyError, OSError):
        pass
    fail(f"{src}: {what}: no such fact")


def expand(text, base, src, including=()):
    for m in LOOSE.finditer(text):
        if not PLACE.fullmatch(m.group(0)):
            fail(f"{src}: malformed placeholder {m.group(0)!r} (no spaces, one colon, a path)")

    def sub(m):
        kind, name, what = m.group(1), m.group(2), m.group(0)
        if kind == "font":
            return b64(KIT / "fonts" / name, src, what)
        if kind == "fact":
            return fact(name, src, what)
        if kind == "kit":
            path = KIT / name
            if path.suffix.lower() == ".js":
                return re.sub(r"</(script)", r"<\\/\1", read(path, src, what), flags=re.I)
            return expand_file(path, KIT, f"kit/{name}", src, what, including)
        if kind == "draw":
            script, _, arg = name.partition("#")
            return draw(base / script, arg, src)
        path = base / name
        if kind == "css":
            return expand_file(path, path.parent, str(path), src, what, including)
        if kind == "js":
            return re.sub(r"</(script)", r"<\\/\1", read(path, src, what), flags=re.I)
        if kind == "svg":
            svg = re.sub(r"<\?xml[^>]*\?>|<!DOCTYPE[^>]*>", "", read(path, src, what), flags=re.I)
            return svg.strip()
        mime = MIME.get(path.suffix.lower())
        if not mime:
            fail(f"{src}: {what}: {path.suffix or 'no extension'} is not an image type this kit knows")
        return f"data:{mime};base64,{b64(path, src, what)}"

    return PLACE.sub(sub, text)


def expand_file(path, base, label, src, what, including):
    resolved = path.resolve()
    if resolved in including:
        chain = " -> ".join(str(p) for p in (*including, resolved))
        fail(f"{src}: {what}: includes itself: {chain}")
    return expand(read(path, src, what), base, label, (*including, resolved))


class DocumentShell(HTMLParser):
    TAGS = {"html", "head", "body"}
    CDATA_CONTENT_ELEMENTS = (
        *HTMLParser.CDATA_CONTENT_ELEMENTS, "title", "textarea", "iframe",
        "xmp", "noembed", "noframes", "noscript", "plaintext",
    )

    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.lines = [0, *(match.end() for match in re.finditer("\n", html))]
        self.spans = []
        self.template_depth = 0
        self.has_skeleton = False
        self.has_body_attributes = False
        self.feed(html)
        self.close()

    def remove(self, length=None):
        line, column = self.getpos()
        start = self.lines[line - 1] + column
        end = start + length if length is not None else self.html.index(">", start) + 1
        while end < len(self.html) and self.html[end].isspace():
            end += 1
        self.spans.append((start, end))

    def handle_decl(self, decl):
        if not self.template_depth and decl.lower().startswith("doctype "):
            self.remove()

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.template_depth += 1
        if self.template_depth:
            return
        if tag in self.TAGS:
            self.has_skeleton = True
            self.has_body_attributes |= tag == "body" and bool(attrs)
        elif tag == "meta":
            attributes = dict(attrs)
            if "charset" not in attributes and (attributes.get("name") or "").lower() != "viewport":
                return
        else:
            return
        self.remove(len(self.get_starttag_text()))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "template" and self.template_depth:
            self.template_depth -= 1
        if not self.template_depth and tag in self.TAGS:
            self.remove()

    def fragment(self):
        parts = []
        end = 0
        for start, stop in self.spans:
            parts.append(self.html[end:start])
            end = stop
        return ("".join(parts) + self.html[end:]).lstrip()


def strip_skeleton(html):
    shell = DocumentShell(html)
    if shell.has_body_attributes:
        print("build: warning: the body tag's attributes are dropped in an Artifact; move them to .wrap", file=sys.stderr)
    html = shell.fragment()
    head = html.encode("utf-8")[:8192].decode("utf-8", "ignore")
    if not re.search(r"<title>[^<]+</title>", head, flags=re.I):
        print("build: warning: no <title> in the first 8 KB; put it above <style>", file=sys.stderr)
    return html


def size(n):
    return f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def write(out, html):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = html.encode("utf-8")
    out.write_bytes(data)
    print(f"{out}: {size(len(data))}")


def main(argv):
    if len(argv) == 2 and argv[0] == "--css":
        return write(argv[1], expand("{{kit:style.css}}", KIT, "kit"))
    if len(argv) == 3 and argv[0] == "--draw":
        script, _, arg = argv[1].partition("#")
        svg = draw(Path(script).resolve(), arg)
        return write(argv[2], expand(BARE, KIT, "kit").replace("<!--drawing-->", svg))
    artifact = len(argv) == 3 and argv[0] == "--artifact"
    if artifact:
        argv = argv[1:]
    if len(argv) != 2 or argv[0].startswith("--"):
        print(__doc__.strip(), file=sys.stderr)
        raise SystemExit(2)
    tmpl = Path(argv[0]).resolve()
    html = expand(read(tmpl, "build", "template"), tmpl.parent, str(tmpl))
    if artifact:
        html = strip_skeleton(html)
    write(argv[1], html)


if __name__ == "__main__":
    main(sys.argv[1:])
