#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Plan or acquire an unshipped lookdev reference within a fixed USD budget."""

import argparse
import base64
import json
import math
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from lookdev_common import is_oracle_path, sha256_bytes, sha256_file  # noqa: E402

# Video rates are USD per second without audio. Audio doubles the estimate.
VIDEO = {
    "fal-seedance2": ("fal-ai/bytedance/seedance-2.0/reference-to-video", 0.18),
    "fal-veo31": ("fal-ai/veo3.1/fast", 0.15),
    "fal-kling3": ("fal-ai/kling-video/v3/pro/image-to-video", 0.14),
}
IMAGE = {
    "fal-flux": ("fal-ai/flux-pro/v1.1-ultra", 0.06),
    "fal-imagen4": ("fal-ai/imagen4", 0.04),
    "openrouter-nano-banana": ("google/gemini-nano-banana-3", 0.04),
}
AUTO_IMAGE = {"image": "fal-imagen4", "4view": "openrouter-nano-banana", "macro": "fal-flux"}
ANCHORS = {
    "earth": "Photoreal 1G cinematic lighting, atmospheric scattering, gravity settling, "
    "natural air drag, ambient sky fill.",
    "hard-vacuum": "Hard vacuum, zero-G, zero-atmosphere, single 0.53 deg solar disc directional "
    "lighting, razor-hard shadows, pure black void background, ballistic straight-line "
    "ejecta, symmetric radial expansion, blackbody radiative cooling.",
    "stylized": "Artistic silhouette, clear value grouping, deliberate palette readability. "
    "No photoreal physical constraints.",
}
EXCLUSIONS = (
    "rising flames, teardrop flame, billowing smoke, air drag, aerodynamic banking, "
    "blue nebula fill"
)
FRAMING = {
    "4view": "Orthographic 4-view turnaround: front, side, rear, top/three-quarter, "
    "consistent scale and lighting across all views.",
    "macro": "Close-up macro surface detail, resolving texture, edges, and fine relief.",
}
QUEUE = "https://queue.fal.run/"
DIRECT = "https://fal.run/"
OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument("--target", required=True)
    parser.add_argument("--kind", choices=["video", *AUTO_IMAGE], required=True)
    parser.add_argument("--regime", choices=ANCHORS, default="earth", help="Visual regime")
    parser.add_argument(
        "--provider", choices=["auto", *VIDEO, *IMAGE], default="auto", help="Generation backend"
    )
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--ref-video", type=Path)
    parser.add_argument("--ref-image", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--duration-s", type=float, default=5.0, help="Requested video seconds")
    parser.add_argument("--audio", action="store_true", help="Generate audio for video")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print plan without network or writes"
    )
    return parser.parse_args()


def guard_directory(directory: Path) -> None:
    # The shared guard also recognizes lexical paths. Resolve again to catch symlink and .. escapes.
    if not is_oracle_path(directory) or not is_oracle_path(directory.resolve()):
        raise ValueError("--out-dir must be inside ref_oracles/")
    if directory.exists() and not directory.is_dir():
        raise ValueError("--out-dir must be a directory")


def write_oracle_bytes(path: Path, data: bytes) -> None:
    guard_directory(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace the directory entry without following an existing file link.
    with TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / path.name
        staged.write_bytes(data)
        staged.replace(path)


def write_oracle_json(path: Path, data: dict[str, Any]) -> None:
    if not is_oracle_path(path):
        raise ValueError("Provenance must stay inside ref_oracles/")
    write_oracle_bytes(path, (json.dumps(data, indent=2, allow_nan=False) + "\n").encode())


def select_provider(args: argparse.Namespace) -> str:
    if args.provider != "auto":
        if (args.provider in VIDEO) != (args.kind == "video"):
            raise ValueError(f"Incompatible provider {args.provider} for kind {args.kind}")
        return args.provider
    if args.kind != "video":
        return AUTO_IMAGE[args.kind]
    if args.ref_video:
        return "fal-seedance2"
    return "fal-kling3" if args.ref_image else "fal-veo31"


def plan(args: argparse.Namespace) -> dict[str, Any]:
    guard_directory(args.out_dir)
    if not args.prompt.strip() or not args.target.strip():
        raise ValueError("--prompt and --target must be non-empty")
    if not math.isfinite(args.budget_usd) or args.budget_usd < 0:
        raise ValueError("--budget-usd must be finite and non-negative")
    if not math.isfinite(args.duration_s) or args.duration_s <= 0:
        raise ValueError("--duration-s must be finite and positive")
    provider = select_provider(args)
    video = args.kind == "video"
    endpoint, rate = (VIDEO if video else IMAGE)[provider]
    audio = video and args.audio
    cost = round(rate * (2 if audio else 1) * args.duration_s if video else rate, 4)
    if cost > args.budget_usd:
        raise ValueError(
            f"Estimated cost ${cost:.4f} exceeds budget ${args.budget_usd:.4f}. "
            "Choose a cheaper request or increase --budget-usd."
        )
    refs = []
    for kind, path in (("video", args.ref_video), ("image", args.ref_image)):
        if path is not None:
            if not path.is_file():
                raise ValueError(f"Missing reference {kind}: {path}")
            refs.append({"kind": kind, "path": str(path), "sha256": sha256_file(path)})
    anchor = ANCHORS[args.regime]
    negative = EXCLUSIONS if args.regime == "hard-vacuum" else ""
    lines = [args.prompt.strip(), anchor]
    if args.kind in FRAMING:
        lines.append(FRAMING[args.kind])
    if negative:
        lines.append(f"Exclude: {negative}.")
    return {
        "dry_run": args.dry_run,
        "target": args.target,
        "kind": args.kind,
        "regime": args.regime,
        "provider": provider,
        "endpoint": endpoint,
        "audio_enabled": audio,
        "duration_s": args.duration_s,
        "estimated_cost_usd": cost,
        "budget_usd": args.budget_usd,
        "regime_anchor": anchor,
        "effective_prompt": "\n".join(lines),
        "negative_prompt": negative,
        "ref_inputs": refs,
        "output_files": [],
        "provenance_path": str(args.out_dir / "oracle_provenance.json"),
    }


def fetch(
    url: str, payload: dict | None = None, *, authenticated: bool = False
) -> tuple[bytes, str]:
    """Keep credentials off redirects and downloads. Never surface provider text or signed URLs."""
    if not url.startswith("https://"):
        raise ValueError("Expected an HTTPS provider URL")
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if authenticated:
        if url == OPENROUTER:
            scheme, name = "Bearer", "OPENROUTER_API_KEY"
        elif url.startswith((QUEUE, DIRECT)):
            scheme, name = "Key", "FAL_KEY"
        else:
            raise ValueError("Untrusted provider URL")
        key = os.environ.get(name)
        if not key:
            raise ValueError("Missing provider credential. Configure it before a live run.")
        request.add_unredirected_header("Authorization", f"{scheme} {key}")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read(), response.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Provider HTTP {exc.code}. Check credentials and request parameters."
        ) from None
    except (OSError, HTTPException, ValueError):
        raise RuntimeError(
            "Provider request failed. Check network and provider settings."
        ) from None


def api(url: str, payload: dict | None = None) -> dict:
    raw, _ = fetch(url, payload, authenticated=True)
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError("Provider returned an unsuccessful response")
    return result


def data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def video_url(args: argparse.Namespace, receipt: dict) -> str:
    duration = (
        str(args.duration_s) if not args.duration_s.is_integer() else str(int(args.duration_s))
    )
    payload = {
        "prompt": receipt["effective_prompt"],
        "generate_audio": bool(args.audio),
        "duration": duration + ("s" if receipt["provider"] == "fal-veo31" else ""),
    }
    if receipt["provider"] == "fal-seedance2":
        if args.ref_video:
            payload["video_urls"] = [data_uri(args.ref_video)]
        if args.ref_image:
            payload["image_urls"] = [data_uri(args.ref_image)]
    elif receipt["provider"] == "fal-kling3" and args.ref_image:
        payload["start_image_url"] = data_uri(args.ref_image)
    endpoint = receipt["endpoint"]
    job = api(QUEUE + endpoint, payload)
    model = "/".join(endpoint.split("/")[:2])
    result_url = job.get("response_url") or f"{QUEUE}{model}/requests/{job['request_id']}"
    status_url = job.get("status_url") or result_url + "/status"
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        status = api(status_url)["status"]
        if status == "COMPLETED":
            return api(result_url)["video"]["url"]
        if status not in ("IN_QUEUE", "IN_PROGRESS"):
            raise RuntimeError("Video generation failed")
        time.sleep(2)
    raise RuntimeError("Video queue timed out. Check the job before resubmitting.")


def media_url(args: argparse.Namespace, receipt: dict) -> str:
    if args.kind == "video":
        return video_url(args, receipt)
    prompt = receipt["effective_prompt"]
    if receipt["provider"] == "openrouter-nano-banana":
        content = [{"type": "text", "text": prompt}]
        if args.ref_image:
            content.append({"type": "image_url", "image_url": {"url": data_uri(args.ref_image)}})
        result = api(
            OPENROUTER,
            {
                "model": receipt["endpoint"],
                "modalities": ["image", "text"],
                "messages": [{"role": "user", "content": content}],
            },
        )
        return result["choices"][0]["message"]["images"][0]["image_url"]["url"]
    result = api(DIRECT + receipt["endpoint"], {"prompt": prompt, "num_images": 1})
    return result["images"][0]["url"]


def download(url: str, video: bool) -> tuple[bytes, str]:
    if url.startswith("data:"):
        header, encoded = url.split(",", 1)
        if not header.endswith(";base64"):
            raise ValueError("Expected a base64 media response")
        mime = header[5:].split(";")[0]
        data = base64.b64decode(encoded, validate=True)
    else:
        data, mime = fetch(url)
    if not data:
        raise ValueError("Provider returned empty media")
    choices = (".mp4", ".mov", ".webm") if video else (".png", ".jpg", ".jpeg", ".webp")
    ext = mimetypes.guess_extension(mime)
    if ext not in choices and not url.startswith("data:"):
        ext = Path(urlsplit(url).path).suffix.lower()
    return data, ext if ext in choices else choices[0]


def acquire(args: argparse.Namespace) -> dict:
    receipt = plan(args)
    if args.dry_run:
        return receipt
    try:
        data, ext = download(media_url(args, receipt), args.kind == "video")
    except (KeyError, IndexError, AttributeError, TypeError, json.JSONDecodeError, UnicodeError):
        raise RuntimeError("Invalid provider response or missing media") from None
    target = re.sub(r"[^A-Za-z0-9_-]+", "_", args.target).strip("_") or "target"
    output = args.out_dir / f"{target}_{args.kind}{ext}"
    write_oracle_bytes(output, data)
    receipt["output_files"].append({"path": str(output), "sha256": sha256_bytes(data)})
    write_oracle_json(Path(receipt["provenance_path"]), receipt)
    return receipt


if __name__ == "__main__":
    try:
        print(json.dumps(acquire(arguments()), indent=2, allow_nan=False))
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(f"acquire_oracle: {exc}")
