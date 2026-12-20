#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow", "pyyaml"]
# ///
"""Compose aligned oracle, beauty, and optional clay views into a comparison PNG."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont, ImageOps

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    check_media_output,
    extract_video_keyframes,
    is_image,
    is_video,
)

BACKGROUND = "#0B0D10"
PANEL = "#12161C"
BORDER = "#1E242D"
TEXT = "#E6ECF2"
MUTED = "#8B99AA"
EMPTY = "#11151B"
HEADERS = ("ORACLE", "CANDIDATE BEAUTY", "CANDIDATE CLAY / SILHOUETTE")
GAP = 12
HEADER_HEIGHT = 40
TITLE_HEIGHT = 52


def context_panel(value: str) -> tuple[str, Path]:
    label, _, path = value.partition("=")
    if not label.strip() or not path.strip():
        raise argparse.ArgumentTypeError("expected a non-empty LABEL=PATH")
    return label, Path(path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    for name in ("oracle", "beauty", "clay", "mounted-image"):
        parser.add_argument(
            f"--{name}",
            type=Path,
            action="extend",
            nargs="+",
            required=name == "oracle",
            default=[],
        )
    parser.add_argument("--context-panel", type=context_panel, action="append", default=[],
                        metavar="LABEL=PATH", help="Append a labeled context column")
    parser.add_argument("--video-strip", type=Path, help="Append sampled video frames to beauty")
    parser.add_argument("--frames", type=int, default=6, help="Frames per video")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--title")
    parser.add_argument(
        "--labels", nargs="+", help="Column names in order, separated by commas or spaces"
    )
    parser.add_argument("--cell-width", type=int, default=1024, help="Cell width in pixels")
    parser.add_argument("--cell-height", type=int, default=768, help="Cell height in pixels")
    args = parser.parse_args()
    if args.video_strip:
        if not is_video(args.video_strip):
            parser.error("--video-strip expects a video")
        args.beauty.append(args.video_strip)
    if not args.beauty:
        parser.error("provide --beauty or --video-strip")
    if args.frames < 1 or min(args.cell_width, args.cell_height) < 3:
        parser.error("provide positive --frames and cell dimensions of at least 3 pixels")
    return args


def expand_media(paths: list[Path], directory: Path, frames: int) -> list[Path]:
    images = []
    for i, path in enumerate(paths):
        if not path.is_file():
            raise ValueError(f"Missing media: {path}")
        if is_video(path):
            images.extend(extract_video_keyframes(path, directory / str(i), frames))
        elif is_image(path):
            images.append(path)
        else:
            raise ValueError(f"Unsupported media: {path}")
    return images


def column_labels(values: list[str] | None, defaults: list[str]) -> list[str]:
    labels = defaults.copy()
    count = len(labels)
    if values:
        joined = " ".join(values)
        custom = joined.split(",") if "," in joined else values
        if len(custom) == 1 and count > 1:
            custom = custom[0].split(maxsplit=count - 1)
        if len(custom) > count:
            raise ValueError("More labels than columns")
        for i, label in enumerate(custom):
            labels[i] = label.strip() or labels[i]
    return labels


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):
        try:
            return ImageFont.truetype("DejaVuSans.ttf", size)
        except OSError:
            return ImageFont.load_default()


def centered(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    size: int,
    color: str = TEXT,
) -> None:
    x, y, right, bottom = box
    face = font(size)
    available = max(1, right - x - 8)
    length = draw.textlength(text, font=face)
    if length > available:
        face = font(max(6, int(size * available / length)))
    while text and draw.textlength(text, font=face) > available:
        text = text[:-1]
    left, top, w, h = draw.textbbox((0, 0), text, font=face)
    draw.text(
        ((x + right - w - left) // 2, (y + bottom - h - top) // 2), text, font=face, fill=color
    )


def paste_view(canvas: Image.Image, path: Path, x: int, y: int, width: int, height: int) -> None:
    with Image.open(path) as source:
        oriented = ImageOps.exif_transpose(source).convert("RGBA")
        view = ImageOps.contain(oriented, (width - 2, height - 2), Image.Resampling.LANCZOS)
        origin = (x + (width - view.width) // 2, y + (height - view.height) // 2)
        canvas.paste(view, origin, view.getchannel("A"))


def compose(
    columns: list[list[Path]], labels: list[str], title: str | None, width: int, height: int
) -> Image.Image:
    rows = max(map(len, columns))
    header_y = GAP + (TITLE_HEIGHT if title else 0)
    first_y = header_y + HEADER_HEIGHT + GAP
    total_width = GAP + len(columns) * (width + GAP)
    canvas = Image.new("RGB", (total_width, first_y + rows * (height + GAP)), BACKGROUND)
    draw = ImageDraw.Draw(canvas)
    if title:
        bar = (0, 0, total_width - 1, TITLE_HEIGHT - 1)
        draw.rectangle(bar, fill=PANEL)
        centered(draw, bar, title, 22)
    for i, column in enumerate(columns):
        x = GAP + i * (width + GAP)
        header = (x, header_y, x + width - 1, header_y + HEADER_HEIGHT - 1)
        draw.rectangle(header, fill=PANEL)
        centered(draw, header, labels[i], 17)
        for row in range(rows):
            y = first_y + row * (height + GAP)
            cell = (x, y, x + width - 1, y + height - 1)
            if row >= len(column):
                draw.rectangle(cell, fill=EMPTY, outline=BORDER)
                centered(draw, cell, "N/A", 15, MUTED)
                continue
            paste_view(canvas, column[row], x, y, width, height)
            draw.rectangle(cell, outline=BORDER)
            if rows > 1 and width >= 52 and height >= 32:
                badge = (x + 6, y + 6, x + 46, y + 26)
                draw.rounded_rectangle(badge, radius=4, fill=PANEL, outline=BORDER)
                centered(draw, badge, f"F{row + 1:02d}", 12)
    return canvas


def main() -> None:
    args = parse_args()
    sources = [args.oracle, args.beauty]
    if args.clay:
        sources.append(args.clay)
    defaults = list(HEADERS[:len(sources)])
    if args.mounted_image:
        sources.append(args.mounted_image)
        defaults.append("MOUNTED CONTEXT")
    for label, path in args.context_panel:
        sources.append([path])
        defaults.append(label)
    out = check_media_output(args.out, [p for column in sources for p in column], "grid")
    labels = column_labels(args.labels, defaults)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        columns = [
            expand_media(paths, Path(temp) / str(i), args.frames) for i, paths in enumerate(sources)
        ]
        grid = compose(columns, labels, args.title, args.cell_width, args.cell_height)
        grid.save(out, format="PNG")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"compose_grid: {exc}") from exc
