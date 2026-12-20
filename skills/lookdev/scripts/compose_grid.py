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
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    SAMPLING_MODES,
    check_media_output,
    extract_video_keyframes_with_telemetry,
    is_image,
    is_video,
    render_silhouette_diff_image,
    write_json,
)

BACKGROUND = "#0B0D10"
PANEL = "#12161C"
BORDER = "#1E242D"
TEXT = "#E6ECF2"
MUTED = "#8B99AA"
EMPTY = "#11151B"
PEAK = "#F59E0B"
Frame = dict[str, Any]
Cell = tuple[Path, Frame | None]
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
    parser.add_argument("--sampling", choices=SAMPLING_MODES, default="uniform")
    parser.add_argument("--telemetry-out", type=Path, default=None)
    parser.add_argument("--silhouette-diff", action="store_true")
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


def expand_media(
    paths: list[Path], directory: Path, frames: int, sampling: str = "uniform",
    *, telemetries: list[dict[str, Any]] | None = None,
) -> tuple[list[Path], list[Frame | None]]:
    images = []
    records: list[Frame | None] = []
    video_index = 0
    for i, path in enumerate(paths):
        if not path.is_file():
            raise ValueError(f"Missing media: {path}")
        if is_video(path):
            samples, telemetry = extract_video_keyframes_with_telemetry(
                path, directory / str(i), frames=frames, sampling=sampling
            )
            images.extend(samples)
            video_index += 1
            records.extend(dict(rec, video_index=video_index) for rec in telemetry["sampled_frames"])
            if telemetries is not None:
                # The grid's temporary keyframes do not survive this invocation.
                frames_out = [{k: v for k, v in rec.items() if k != "image_path"}
                              for rec in telemetry["sampled_frames"]]
                telemetries.append(dict(telemetry, sampled_frames=frames_out))
        elif is_image(path):
            images.append(path)
            records.append(None)
        else:
            raise ValueError(f"Unsupported media: {path}")
    return images, records


def align_event_rows(
    oracle: list[Cell], beauty: list[Cell],
) -> tuple[list[Cell | None], list[Cell | None]]:
    """Pair successive videos by offset without merging duplicate offsets across clips."""
    def keyed(column: list[Cell]) -> dict[tuple[int, int, int], Cell]:
        cells = {}
        video = static = 0
        for cell in column:
            record = cell[1]
            if record is None:
                cells[video, 1, static] = cell
                static += 1
            else:
                video, static = record["video_index"], 0
                cells[video, 0, record["offset_from_peak"]] = cell
        return cells

    left, right = keyed(oracle), keyed(beauty)
    keys = sorted(left.keys() | right.keys())
    return [left.get(k) for k in keys], [right.get(k) for k in keys]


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


def draw_badge(
    canvas: Image.Image, x: int, y: int, width: int, height: int, text: str, peak: bool = False,
) -> None:
    # Scale the complete badge for small cells, keeping the luma value visible.
    badge_width = int(font(12).getlength(text)) + 14
    badge = Image.new("RGB", (badge_width, 21), PANEL)
    draw = ImageDraw.Draw(badge)
    box = (0, 0, badge_width - 1, 20)
    draw.rectangle(box, outline=PEAK if peak else BORDER)
    centered(draw, box, text, 12, PEAK if peak else TEXT)
    margin = min(6, (min(width, height) - 1) // 2)
    badge.thumbnail((width - 2 * margin, height - 2 * margin), Image.Resampling.LANCZOS)
    canvas.paste(badge, (x + margin, y + margin))


def compose(
    columns: list[list[Cell | None]], labels: list[str], title: str | None, width: int, height: int,
    silhouette_diff: bool = False,
) -> Image.Image:
    rows = max(map(len, columns))
    header_y = GAP + (TITLE_HEIGHT if title else 0)
    first_y = header_y + HEADER_HEIGHT + GAP
    total_width = GAP + len(labels) * (width + GAP)
    canvas = Image.new("RGB", (total_width, first_y + rows * (height + GAP)), BACKGROUND)
    draw = ImageDraw.Draw(canvas)
    if title:
        bar = (0, 0, total_width - 1, TITLE_HEIGHT - 1)
        draw.rectangle(bar, fill=PANEL)
        centered(draw, bar, title, 22)

    def view_at(index: int, row: int) -> Cell | None:
        column = columns[index]
        return column[row] if row < len(column) else None

    for i, label in enumerate(labels):
        x = GAP + i * (width + GAP)
        header = (x, header_y, x + width - 1, header_y + HEADER_HEIGHT - 1)
        draw.rectangle(header, fill=PANEL)
        centered(draw, header, label, 17)
        for row in range(rows):
            y = first_y + row * (height + GAP)
            cell = (x, y, x + width - 1, y + height - 1)
            badge_text = None
            peak = False
            is_diff = silhouette_diff and i == len(columns)
            view = view_at(0 if is_diff else i, row)
            beauty = view_at(1, row) if is_diff else None
            if view is None or (is_diff and beauty is None):
                draw.rectangle(cell, fill=EMPTY, outline=BORDER)
                centered(draw, cell, "N/A", 15, MUTED)
                continue
            path, record = view
            if beauty is not None:
                diff, iou = render_silhouette_diff_image(path, beauty[0], width, height)
                canvas.paste(diff, (x, y))
                badge_text = f"IoU:{iou:.2f}"
            else:
                paste_view(canvas, path, x, y, width, height)
                if record is not None:
                    offset = record["offset_from_peak"]
                    peak = offset == 0
                    off_str = "t0" if peak else f"t0{offset:+d}"
                    badge_text = f"f{record['frame_idx']:03d} ({off_str}) Y:{record['peak_luma']:.0f}"
            draw.rectangle(cell, outline=PEAK if peak else BORDER, width=2 if peak else 1)
            if badge_text:
                draw_badge(canvas, x, y, width, height, badge_text, peak)
            elif rows > 1 and width >= 52 and height >= 32:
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
    if args.silhouette_diff:
        defaults.append("SILHOUETTE DIFF")
    inputs = [p for column in sources for p in column]
    out = check_media_output(args.out, inputs, "grid")
    if args.telemetry_out:
        check_media_output(args.telemetry_out, [*inputs, out], "telemetry")
        if args.telemetry_out.resolve() == out.resolve():
            raise ValueError("Grid and telemetry require separate output paths")
    labels = column_labels(args.labels, defaults)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        columns = []
        videos = []
        for i, paths in enumerate(sources):
            telemetry = [] if args.telemetry_out else None
            images, records = expand_media(
                paths, Path(temp) / str(i), args.frames, args.sampling, telemetries=telemetry
            )
            columns.append(list(zip(images, records, strict=True)))
            if telemetry:
                videos.extend(dict(t, column=defaults[i], column_index=i) for t in telemetry)
        if args.sampling == "event-log" and all(
            any(record is not None for _, record in column) for column in columns[:2]
        ):
            columns[0], columns[1] = align_event_rows(columns[0], columns[1])
        grid = compose(columns, labels, args.title, args.cell_width, args.cell_height,
                       silhouette_diff=args.silhouette_diff)
        grid.save(out, format="PNG")
        if args.telemetry_out and videos:
            write_json(args.telemetry_out, {"sampling_mode": args.sampling, "videos": videos})


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"compose_grid: {exc}") from exc
