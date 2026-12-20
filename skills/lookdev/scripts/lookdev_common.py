#!/usr/bin/env python3
"""Shared contracts, local Claude invocation, and media utilities for lookdev."""

import hashlib
import json
import math
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from statistics import correlation, median
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image

EMPTY_MCP_CONFIG = '{"mcpServers":{}}'
HANDOFF_MAX_BYTES = 16_384
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RECEIPT_KEYS = {"oracle_files", "oracle_digest", "keyframe_paths"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
SAMPLING_MODES = ("uniform", "event-log")
ORACLE_SCOPES = ("full_match", "physics_and_palette_only")
EVENT_LOG_OFFSETS = (-2, -1, 0, 1, 2, 4, 8, 16, 32)
HARD_VACUUM_TELEMETRY_DEFAULTS = {
    "border_alpha_max": 0.0,
    "shadow_p05_max": 12.0,
    "min_r_expansion": 1.0,
    "max_r_decel_drop": 0.15,
}


def _axis(key: str, label: str, weight: float, criteria: str) -> dict[str, Any]:
    return {"key": key, "label": label, "weight": weight, "criteria": criteria}


RUBRICS: dict[str, dict[str, Any]] = {
    "model": {
        "description": "3D ships, props, and architecture",
        "axes": [
            _axis("silhouette_proportions", "Silhouette & Proportions", 0.30,
                  "Compare outline, mass ratios, and negative space in matched views."),
            _axis("modular_structural_detail", "Modular/Structural Detail", 0.25,
                  "Check joints, repetition, and depth in clay."),
            _axis("material_surface_response", "Material/Surface Response", 0.25,
                  "Compare reflectance, roughness, and wear under matched lighting."),
            _axis("in_engine_readability", "In-Engine Readability", 0.20,
                  "Check focal hierarchy and separation at gameplay scale."),
        ],
    },
    "vfx": {
        "description": "Beams, plumes, explosions, and particles",
        "axes": [
            _axis("motion_timing_curve", "Motion & Timing Curve", 0.30,
                  "Compare onset, acceleration, peak, and decay across frames."),
            _axis("luminance_color_temperature", "Luminance/Color Temperature", 0.25,
                  "Check peak brightness, hue shifts, and glow falloff."),
            _axis("silhouette_noise_detail", "Silhouette/Noise Detail", 0.25,
                  "Compare core shape, edge breakup, and turbulence scale."),
            _axis("frame_time_readability", "Frame-Time & Readability", 0.20,
                  "Check temporal clarity and measured frame cost where supplied."),
        ],
    },
    "shader": {
        "description": "Planets, environments, and materials",
        "axes": [
            _axis("macro_lighting_silhouette", "Macro Lighting & Silhouette", 0.30,
                  "Compare light direction, terminator, and rim shape."),
            _axis("micro_surface_closeup_fidelity", "Micro-Surface/Close-Up Fidelity", 0.25,
                  "Inspect detail scale, seams, and repetition at close range."),
            _axis("physical_color_accuracy", "Physical/Color Accuracy", 0.25,
                  "Compare albedo, scattering, and highlight color."),
            _axis("gpu_cost_stability", "GPU Cost & Stability", 0.20,
                  "Check aliasing, flicker, and measured GPU cost where supplied."),
        ],
    },
    "hard_vacuum_vfx": {
        "description": "Zero-gravity effects in hard vacuum",
        "axes": [
            _axis("vacuum_kinematics_timing", "Vacuum Kinematics & Timing", 0.30,
                  "Track ballistic ejecta and expansion speed against frame times."),
            _axis("optical_spectrum_blackbody", "Optical Spectrum & Blackbody", 0.25,
                  "Compare peak emission, color shift during radiative cooling, and shadow levels."),
            _axis("zero_g_morphology_detail", "Zero-G Morphology & Detail", 0.25,
                  "Inspect radial symmetry, fragment breakup, and absence of buoyancy."),
            _axis("in_engine_readability", "In-Engine Readability", 0.20,
                  "Check gameplay-scale contrast, flash duration, and recovery of detail."),
        ],
        "hard_fail_penalties": [
            "teardrop buoyant flames", "curling smoke plumes", "decelerating sparks",
            "aerodynamic missile banking", "grey ambient fill",
        ],
    },
    "modular_component": {
        "description": "Modular components in standalone views and mounted-in-context panels",
        "axes": [
            _axis("socket_collar_fit", "Socket & Collar Fit", 0.30,
                  "Inspect mounting alignment, gaps, and intersections at the collar."),
            _axis("mounted_scale_coherence", "Mounted Scale Coherence", 0.25,
                  "Compare proportions to the host and adjacent modules."),
            _axis("material_swatch_match", "Material Swatch Match", 0.25,
                  "Compare albedo, roughness, and highlights to matched swatches."),
            _axis("lod_silhouette_readability", "LOD Silhouette Readability", 0.20,
                  "Check outline continuity and identifying details across LODs."),
        ],
    },
}


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def assert_sha256_hex(value: Any, label: str = "sha256") -> str:
    if not is_sha256_hex(value):
        raise ValueError(f"{label} must be a 64-character lowercase SHA-256 hex string")
    return value


def assert_finite_score(value: Any, label: str = "score") -> float:
    if type(value) not in (int, float) or not 0 <= value <= 10:
        raise ValueError(f"{label} must be a finite number in [0, 10]")
    return float(value)


def truncate_utf8_bytes(
    data: bytes, limit: int = HANDOFF_MAX_BYTES, marker: bytes = b"\n[truncated]\n"
) -> bytes:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    if len(data) <= limit:
        return data
    prefix = data[:max(0, limit - len(marker))]
    return prefix.decode(errors="ignore").encode() + marker[:limit]


def sha256_file(path: str | Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_files(paths: Sequence[str | Path]) -> str:
    return digest_file_pairs([(Path(p).name, sha256_file(p)) for p in paths])


def digest_file_pairs(pairs: Sequence[tuple[str, str]]) -> str:
    """Combine basenames and hex hashes, reusing the manifest for large videos."""
    return sha256_bytes(json.dumps(sorted(pairs), separators=(",", ":")).encode())


def is_oracle_path(path: str | Path) -> bool:
    p = Path(path)
    return any(part.casefold() == "ref_oracles" for part in p.parts) or any(
        part.casefold() == "ref_oracles" for part in p.resolve(strict=False).parts
    )


def assert_not_oracle_output(path: str | Path, label: str = "output") -> Path:
    if is_oracle_path(path):
        raise ValueError(f"OPSEC: {label} cannot write to read-only ref_oracles: {path}")
    return Path(path)


def check_media_output(path: Path, inputs: Sequence[Path], label: str) -> Path:
    """Protect source media even when supplied outside the reference directory."""
    assert_not_oracle_output(path, label)
    if path.is_file() and any(source.is_file() and path.samefile(source) for source in inputs):
        raise ValueError(f"OPSEC: {label} would overwrite input media: {path}")
    return path


def build_claude_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = (os.environ if base_env is None else base_env).copy()
    env.pop("CLAUDECODE", None)
    env.pop("ANTHROPIC_API_KEY", None)
    return env


def build_claude_cmd(*, prompt: str, schema_json: str, add_dirs: Sequence[str | Path],
                     model: str = "opus", effort: str = "high") -> list[str]:
    cmd = [
        "claude", "-p", prompt, "--model", model, "--effort", effort, "--output-format", "json",
        "--disable-slash-commands", "--strict-mcp-config", "--mcp-config", EMPTY_MCP_CONFIG,
        "--no-session-persistence", "--tools", "Read", "--allowedTools", "Read",
        "--permission-mode", "dontAsk", "--json-schema", schema_json,
    ]
    for directory in dict.fromkeys(Path(d).resolve() for d in add_dirs):
        cmd.extend(["--add-dir", str(directory)])
    return cmd


def _first_object(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char == "{":
            try:
                return decoder.raw_decode(text, index)[0]
            except json.JSONDecodeError:
                continue
    raise ValueError("Expected a JSON object from Claude")


def extract_json_from_claude_stdout(stdout: str) -> dict[str, Any]:
    raw = json.loads(stdout)
    if not isinstance(raw, dict):
        raise ValueError("Expected a Claude JSON object")
    if raw.get("is_error"):
        raise RuntimeError(f"Claude error: {raw.get('result', raw)}")
    if isinstance(raw.get("structured_output"), dict):
        return raw["structured_output"]
    if isinstance(raw.get("result"), str):
        return _first_object(raw["result"])
    if raw.get("type") == "result":
        raise ValueError("Claude returned no structured result")
    return raw


def run_claude_json(*, prompt: str, schema: dict[str, Any], add_dirs: Sequence[str | Path],
                    validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                    model: str = "opus", effort: str = "high", max_attempts: int = 2,
                    timeout: int = 300) -> dict[str, Any]:
    for attempt in range(1, max_attempts + 1):
        cmd = build_claude_cmd(prompt=prompt, schema_json=json.dumps(schema), add_dirs=add_dirs,
                               model=model, effort=effort)
        result = subprocess.run(cmd, env=build_claude_env(), capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"Claude exited {result.returncode}: {result.stderr[-2000:]}")
        try:
            payload = extract_json_from_claude_stdout(result.stdout)
            return validator(payload) if validator else payload
        except ValueError as exc:
            if attempt == max_attempts:
                raise
            prompt += f"\nCorrect the JSON ({str(exc)[:200]}). Return one object matching the schema."
    raise ValueError("max_attempts must be positive")


def _rubric(asset_type: str) -> dict[str, Any]:
    if not isinstance(asset_type, str) or asset_type not in RUBRICS:
        raise ValueError(f"Unknown asset_type: {asset_type}")
    return RUBRICS[asset_type]


def compute_weighted_score(asset_type: str, axes: dict[str, Any]) -> float:
    weights = {a["key"]: a["weight"] for a in _rubric(asset_type)["axes"]}
    if not isinstance(axes, dict) or axes.keys() != weights.keys():
        raise ValueError(f"Expected exactly these axes: {', '.join(weights)}")
    return round(sum(weight * assert_finite_score(axes[key], key) for key, weight in weights.items()), 4)


def format_rubric_text(asset_type: str) -> str:
    rubric = _rubric(asset_type)
    lines = [f"{a['key']} ({a['weight']:.2f}) {a['label']}: {a['criteria']}" for a in rubric["axes"]]
    if penalties := rubric.get("hard_fail_penalties"):
        lines.append("Automatic hard-fail penalties (cap affected axis at <= 3.0): " + ", ".join(penalties))
    return "\n".join([rubric["description"], *lines])


def _object(**fields: Any) -> dict[str, Any]:
    return _object_with_optional(fields, {})


def _object_with_optional(
    required_fields: dict[str, Any], optional_fields: dict[str, Any]
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {**required_fields, **optional_fields},
        "required": list(required_fields),
        "additionalProperties": False,
    }


def _array(items: dict[str, Any], **limits: int) -> dict[str, Any]:
    return dict(type="array", items=items, **limits)


def spec_json_schema(asset_type: str) -> dict[str, Any]:
    _rubric(asset_type)
    text = {"type": "string"}
    unit = {"type": "number", "minimum": 0, "maximum": 1}
    component = _object(name=text, proportion=text, placement=text, construction=text)
    material = _object(name=text, albedo_hex=dict(text, pattern="^#[0-9a-fA-F]{6}$"),
                       roughness=unit, metallic=unit, notes=text)
    topology_entry = _object(
        feature=text, ortho_side=text, ortho_top=text, three_quarter=text,
        split_plane=text, reconciled_3d_interpretation=text,
    )
    cross_view_topology = _object(
        views_observed=_array(text), split_planes=_array(topology_entry),
        slots_and_enclosures=_array(topology_entry), aft_enclosures=text,
        conflicts_resolved=_array(text),
    )
    required = dict(
        asset_type=dict(text, enum=[asset_type]), summary=dict(text, minLength=1),
        silhouette_notes=text, structural_components=_array(component), materials=_array(material),
        lighting_and_color=text, motion_notes=_array(text), acceptance_checks=_array(text),
        cross_view_topology=cross_view_topology,
    )
    return _object_with_optional(required, {
        "oracle_scope": dict(text, enum=list(ORACLE_SCOPES)),
        "ignore_oracle_aspects": _array(text),
    })


def validate_schema(value: Any, schema: dict[str, Any], field: str) -> None:
    """Enforce the JSON schema subset used by lookdev."""
    match schema["type"]:
        case "object":
            properties = schema["properties"]
            required = set(schema.get("required", properties))
            if not isinstance(value, dict):
                raise ValueError(f"{field} must be an object")
            if missing := required - value.keys():
                raise ValueError(f"{field} missing required fields: {', '.join(sorted(missing))}")
            if schema.get("additionalProperties", True) is False:
                if extra := value.keys() - properties.keys():
                    raise ValueError(f"{field} unexpected fields: {', '.join(sorted(extra))}")
            for name, item in value.items():
                if name in properties:
                    validate_schema(item, properties[name], f"{field}.{name}")
        case "array":
            if not isinstance(value, list):
                raise ValueError(f"{field} must be a list")
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                raise ValueError(f"{field} allows at most {schema['maxItems']} items")
            for i, item in enumerate(value):
                validate_schema(item, schema["items"], f"{field}[{i}]")
        case "string":
            if not isinstance(value, str) or len(value.strip()) < schema.get("minLength", 0):
                raise ValueError(f"Invalid text for {field}")
            if "enum" in schema and value not in schema["enum"]:
                raise ValueError(f"{field} must be one of {schema['enum']}")
            if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
                raise ValueError(f"{field} must match {schema['pattern']}")
        case "number":
            if type(value) is not int and not (type(value) is float and math.isfinite(value)):
                raise ValueError(f"{field} must be a finite number")
            if not schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf):
                raise ValueError(f"{field} is out of range")
        case "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"{field} must be a boolean")
        case _:
            raise ValueError(f"Unsupported schema type for {field}")


def validate_spec_payload(payload: dict[str, Any], asset_type: str) -> dict[str, Any]:
    validate_schema(payload, spec_json_schema(asset_type), "spec")
    return payload


def validate_spec_receipt(data: dict[str, Any], asset_type: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Expected a spec object")
    selected = asset_type or data.get("asset_type")
    schema = spec_json_schema(selected)
    # Only saved receipts may predate cross-view reconciliation.
    schema["required"].remove("cross_view_topology")
    validate_schema({k: v for k, v in data.items() if k not in RECEIPT_KEYS}, schema, "spec")
    path = {"type": "string", "minLength": 1}
    if "oracle_files" in data or "oracle_digest" in data:
        if "oracle_files" not in data or "oracle_digest" not in data:
            raise ValueError("oracle_files and oracle_digest must be supplied together")
        records = data["oracle_files"]
        record = _object(path=path, kind={"type": "string", "enum": ["image", "video"]},
                         sha256={"type": "string"})
        validate_schema(records, _array(record), "oracle_files")
        if not records:
            raise ValueError("oracle_files must not be empty")
        pairs = [
            (Path(r["path"]).name, assert_sha256_hex(r["sha256"], f"oracle_files[{i}].sha256"))
            for i, r in enumerate(records)
        ]
        if assert_sha256_hex(data["oracle_digest"], "oracle_digest") != digest_file_pairs(pairs):
            raise ValueError("oracle_digest does not match oracle_files")
    if "keyframe_paths" in data:
        validate_schema(data["keyframe_paths"], _array(path), "keyframe_paths")
    return data


def judge_json_schema(asset_type: str) -> dict[str, Any]:
    keys = [a["key"] for a in _rubric(asset_type)["axes"]]
    score = {"type": "number", "minimum": 0, "maximum": 10}
    text = {"type": "string"}
    delta = _object(axis=dict(text, enum=keys), observation=text, exact_fix=text)
    return _object(
        overall=score, axes=_object(**dict.fromkeys(keys, score)), **{"pass": {"type": "boolean"}},
        top_deltas=_array(delta, maxItems=3), clay_findings=_array(text),
        spec_conflicts=_array(text), notes=text,
    )


def _parse_fps(raw: str | None) -> float:
    if not raw or raw in ("0/0", "N/A"):
        return 0.0
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        num, den = float(num_s), float(den_s)
        return num / den if den > 0 else 0.0
    return float(raw)


def probe_video_info(video_path: str | Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(Path(video_path).resolve()),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")
    payload = json.loads(result.stdout)
    streams = payload.get("streams") or []
    if not streams:
        raise ValueError(f"No video stream found in {video_path}")
    stream = streams[0]
    width = int(stream["width"])
    height = int(stream["height"])
    fps = _parse_fps(stream.get("avg_frame_rate")) or _parse_fps(stream.get("r_frame_rate"))
    duration = float((payload.get("format") or {}).get("duration") or 0.0)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"Invalid video duration: {duration}")
    if fps <= 0:
        fps = 24.0
    nb_frames_raw = stream.get("nb_frames")
    nb_frames = int(nb_frames_raw) if nb_frames_raw and str(nb_frames_raw).isdigit() else 0
    return {
        "width": width,
        "height": height,
        "fps": round(fps, 6),
        "duration": round(duration, 6),
        "nb_frames": nb_frames,
    }


def probe_video_duration(video_path: str | Path) -> float:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", str(Path(video_path).resolve())]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")
    duration = float(result.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"Invalid video duration: {duration}")
    return duration


def _percentile_sorted(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def scan_video_luma_transients(
    video_path: str | Path, scan_width: int = 160
) -> dict[str, Any]:
    """Scan all frames via ffmpeg downscaled RGB pipe to find peak transient frame t0."""
    info = probe_video_info(video_path)
    src_w, src_h = info["width"], info["height"]
    w = max(16, min(src_w, scan_width))
    w = w - (w % 2)
    h = max(16, int(round(src_h * (w / max(src_w, 1)))))
    h = h - (h % 2)
    frame_bytes = w * h * 3

    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError:
        np = None

    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(Path(video_path).resolve()),
        "-vf",
        f"scale={w}:{h}:flags=area",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None and proc.stderr is not None

    max_y_list: list[float] = []
    p99_y_list: list[float] = []
    clip_frac_list: list[float] = []
    max_pos_delta_list: list[float] = []
    mean_pos_delta_list: list[float] = []

    prev_luma: Any = None
    try:
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            if np is not None:
                arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
                y = (
                    0.2126 * arr[:, :, 0].astype(np.float32)
                    + 0.7152 * arr[:, :, 1].astype(np.float32)
                    + 0.0722 * arr[:, :, 2].astype(np.float32)
                )
                max_y_list.append(float(y.max()))
                p99_y_list.append(float(np.percentile(y, 99)))
                clip_frac_list.append(float((y >= 250.0).mean()))
                if prev_luma is None:
                    max_pos_delta_list.append(0.0)
                    mean_pos_delta_list.append(0.0)
                else:
                    delta = np.maximum(y - prev_luma, 0.0)
                    max_pos_delta_list.append(float(delta.max()))
                    mean_pos_delta_list.append(float(delta.mean()))
                prev_luma = y
            else:
                mv = memoryview(buf)
                n_px = w * h
                y_vals = [
                    0.2126 * mv[i] + 0.7152 * mv[i + 1] + 0.0722 * mv[i + 2]
                    for i in range(0, frame_bytes, 3)
                ]
                sorted_y = sorted(y_vals)
                max_y_list.append(float(sorted_y[-1]))
                p99_y_list.append(_percentile_sorted(sorted_y, 99.0))
                clip_count = sum(1 for v in y_vals if v >= 250.0)
                clip_frac_list.append(clip_count / n_px)
                if prev_luma is None:
                    max_pos_delta_list.append(0.0)
                    mean_pos_delta_list.append(0.0)
                else:
                    d_max = 0.0
                    d_sum = 0.0
                    for cur, prev in zip(y_vals, prev_luma):
                        diff = cur - prev
                        if diff > 0.0:
                            d_sum += diff
                            if diff > d_max:
                                d_max = diff
                    max_pos_delta_list.append(d_max)
                    mean_pos_delta_list.append(d_sum / n_px)
                prev_luma = y_vals
    finally:
        proc.stdout.close()
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace")
        proc.stderr.close()
        returncode = proc.wait()

    if returncode != 0:
        raise RuntimeError(f"ffmpeg luma scan failed: {stderr_out.strip()}")
    total_frames = len(max_y_list)
    if total_frames == 0:
        raise RuntimeError(f"ffmpeg decoded 0 frames from {video_path}")

    max_mean_delta = max(mean_pos_delta_list) if mean_pos_delta_list else 0.0
    denom = max(max_mean_delta, 1e-6)
    scores = [
        0.40 * (max_y_list[i] / 255.0)
        + 0.20 * (p99_y_list[i] / 255.0)
        + 0.15 * min(1.0, clip_frac_list[i] * 25.0)
        + 0.15 * (max_pos_delta_list[i] / 255.0)
        + 0.10 * (mean_pos_delta_list[i] / denom)
        for i in range(total_frames)
    ]
    peak_frame_idx = max(range(total_frames), key=lambda i: (scores[i], -i))
    return {
        "total_frames": total_frames,
        "peak_frame_idx": int(peak_frame_idx),
        "peak_transient_score": round(float(scores[peak_frame_idx]), 6),
        "scan_width": w,
        "scan_height": h,
        "info": info,
    }


def compute_event_log_indices(
    peak_frame_idx: int,
    total_frames: int,
    offsets: Sequence[int] = EVENT_LOG_OFFSETS,
) -> list[int]:
    if total_frames < 1:
        raise ValueError("total_frames must be positive")
    peak = max(0, min(total_frames - 1, int(peak_frame_idx)))
    target_count = len(offsets)
    if total_frames <= target_count:
        return list(range(total_frames))

    chosen: set[int] = {max(0, min(total_frames - 1, peak + off)) for off in offsets}
    if len(chosen) < target_count:
        for extra in (64, -4, -8, 128, -16, 3, 6, 12, 24, -3, -6, -12, -32):
            idx = peak + extra
            if 0 <= idx < total_frames:
                chosen.add(idx)
                if len(chosen) == target_count:
                    break
    if len(chosen) < target_count:
        step = max(1, (total_frames - 1) // max(target_count, 1))
        for idx in range(0, total_frames, step):
            chosen.add(idx)
            if len(chosen) == target_count:
                break
        for idx in range(total_frames - 1, -1, -1):
            if len(chosen) == target_count:
                break
            chosen.add(idx)
    return sorted(chosen)


def extract_video_frames_by_indices(
    video_path: str | Path, out_dir: str | Path, frame_indices: Sequence[int]
) -> list[Path]:
    indices = sorted(set(int(i) for i in frame_indices))
    if not indices or indices[0] < 0:
        raise ValueError("frame_indices must contain non-negative frame numbers")
    directory = assert_not_oracle_output(out_dir, "keyframe directory")
    outputs = [
        assert_not_oracle_output(directory / f"frame_{i:02d}.png")
        for i in range(1, len(indices) + 1)
    ]
    directory.mkdir(parents=True, exist_ok=True)
    select_expr = "+".join(f"eq(n,{idx})" for idx in indices)
    with TemporaryDirectory(dir=directory) as temp:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(Path(video_path).resolve()),
            "-vf",
            f"select='{select_expr}'",
            "-fps_mode",
            "passthrough",
            "-frames:v",
            str(len(indices)),
            "frame_%02d.png",
        ]
        result = subprocess.run(cmd, cwd=temp, capture_output=True, text=True)
        if result.returncode or not all((Path(temp) / p.name).is_file() for p in outputs):
            raise RuntimeError(
                f"ffmpeg failed to extract frames {indices}: {result.stderr.strip()}"
            )
        for path in outputs:
            (Path(temp) / path.name).replace(path)
    return outputs


def analyze_frame_telemetry(image_path: str | Path) -> dict[str, Any]:
    """Compute quantitative luminance, vacuum shadow, r(t), and blackbody RGB metrics."""
    from PIL import Image

    with Image.open(image_path) as img:
        rgb_img = img.convert("RGB")
        width, height = rgb_img.size
        raw_bytes = rgb_img.tobytes()

    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError:
        np = None

    if np is not None:
        arr = np.frombuffer(raw_bytes, dtype=np.uint8).reshape((height, width, 3))
        r = arr[:, :, 0].astype(np.float64)
        g = arr[:, :, 1].astype(np.float64)
        b = arr[:, :, 2].astype(np.float64)
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b

        peak_luma = float(y.max())
        mean_luma = float(y.mean())
        clip_pct_250 = float((y >= 250.0).mean() * 100.0)
        shadow_p05 = float(np.percentile(y, 5))

        bg = float(np.percentile(y, 50))
        excess = np.maximum(y - bg, 0.0)
        max_excess = float(excess.max())
        if max_excess < 15.0:
            bright_radius_px = 0.0
        else:
            thresh = max(15.0, 0.25 * max_excess)
            mask = excess >= thresh
            weights = excess[mask]
            w_sum = float(weights.sum())
            if w_sum <= 0.0:
                bright_radius_px = 0.0
            else:
                ys_idx, xs_idx = np.nonzero(mask)
                cx = float((xs_idx * weights).sum() / w_sum)
                cy = float((ys_idx * weights).sum() / w_sum)
                dist_sq = (xs_idx - cx) ** 2 + (ys_idx - cy) ** 2
                r_rms = math.sqrt(float((dist_sq * weights).sum() / w_sum))
                bright_radius_px = math.sqrt(2.0) * r_rms

        flat_y = y.ravel()
        top_k = max(1, int(math.ceil(0.01 * flat_y.size)))
        top_idx = np.argpartition(flat_y, -top_k)[-top_k:]
        flat_rgb = arr.reshape((-1, 3)).astype(np.float64)
        mean_rgb = flat_rgb[top_idx].mean(axis=0)
        rgb_sum = float(mean_rgb.sum())
        if rgb_sum > 0.0:
            kelvin_rgb = [round(float(c / rgb_sum), 4) for c in mean_rgb]
        else:
            kelvin_rgb = [0.0, 0.0, 0.0]
    else:
        mv = memoryview(raw_bytes)
        n_px = width * height
        y_vals = [0.0] * n_px
        for idx in range(n_px):
            o = idx * 3
            y_vals[idx] = 0.2126 * mv[o] + 0.7152 * mv[o + 1] + 0.0722 * mv[o + 2]
        sorted_y = sorted(y_vals)
        peak_luma = float(sorted_y[-1])
        mean_luma = sum(y_vals) / n_px
        clip_pct_250 = (sum(1 for v in y_vals if v >= 250.0) / n_px) * 100.0
        shadow_p05 = _percentile_sorted(sorted_y, 5.0)
        bg = _percentile_sorted(sorted_y, 50.0)
        max_excess = max(0.0, peak_luma - bg)
        if max_excess < 15.0:
            bright_radius_px = 0.0
        else:
            thresh = max(15.0, 0.25 * max_excess)
            w_sum = 0.0
            wx = 0.0
            wy = 0.0
            core_pts: list[tuple[int, int, float]] = []
            for idx, yv in enumerate(y_vals):
                ex = yv - bg
                if ex >= thresh:
                    px = idx % width
                    py = idx // width
                    core_pts.append((px, py, ex))
                    w_sum += ex
                    wx += px * ex
                    wy += py * ex
            if w_sum <= 0.0:
                bright_radius_px = 0.0
            else:
                cx = wx / w_sum
                cy = wy / w_sum
                d2_sum = sum(w * ((px - cx) ** 2 + (py - cy) ** 2) for px, py, w in core_pts)
                bright_radius_px = math.sqrt(2.0 * (d2_sum / w_sum))

        top_k = max(1, int(math.ceil(0.01 * n_px)))
        cutoff = sorted_y[-top_k]
        r_sum = g_sum = b_sum = 0.0
        count = 0
        for idx, yv in enumerate(y_vals):
            if yv >= cutoff:
                o = idx * 3
                r_sum += mv[o]
                g_sum += mv[o + 1]
                b_sum += mv[o + 2]
                count += 1
        rgb_sum = r_sum + g_sum + b_sum
        if count > 0 and rgb_sum > 0.0:
            kelvin_rgb = [
                round(r_sum / rgb_sum, 4),
                round(g_sum / rgb_sum, 4),
                round(b_sum / rgb_sum, 4),
            ]
        else:
            kelvin_rgb = [0.0, 0.0, 0.0]

    return {
        "peak_luma": round(peak_luma, 3),
        "mean_luma": round(mean_luma, 3),
        "clip_pct_250": round(clip_pct_250, 4),
        "shadow_p05": round(shadow_p05, 3),
        "bright_radius_px": round(bright_radius_px, 3),
        "dominant_kelvin_rgb": kelvin_rgb,
    }


def _border_bytes(channel: "Image.Image", border_px: int) -> bytes:
    """Sample a single-channel border, counting each corner only once."""
    width, height = channel.size
    if border_px < 1:
        raise ValueError("border_px must be positive")
    if 2 * border_px >= min(width, height):
        return channel.tobytes()
    right, bottom = width - border_px, height - border_px
    return b"".join(channel.crop(box).tobytes() for box in (
        (0, 0, width, border_px), (0, bottom, width, height),
        (0, border_px, border_px, bottom), (right, border_px, width, bottom),
    ))


def _foreground_image(
    image_path: str | Path, alpha_thresh: int = 16, luma_delta: float = 16.0,
) -> tuple["Image.Image", bool]:
    from PIL import Image, ImageOps

    with Image.open(image_path) as source:
        image = ImageOps.exif_transpose(source)
        alpha = image.getchannel("A") if "A" in image.getbands() else None
        transparent = alpha is not None and alpha.getextrema()[0] < 255
        if transparent:
            mask = alpha.point(lambda a: 255 if a > alpha_thresh else 0)
        else:
            luma = image.convert("RGB").convert("L", (0.2126, 0.7152, 0.0722, 0))
            # Estimate the background at the perimeter even for tightly framed subjects.
            background = median(_border_bytes(luma, 1))
            cutoff = (background if background > 1 else 0) + luma_delta
            mask = luma.point(lambda y: 255 if y > cutoff else 0)
    return mask, transparent


def _fit_mask(mask: "Image.Image", size: tuple[int, int] | None) -> "Image.Image":
    from PIL import Image, ImageOps

    if size and size != mask.size:
        return ImageOps.pad(mask, size, method=Image.Resampling.NEAREST, color=0)
    return mask


def _mask_rows(mask: "Image.Image") -> Any:
    try:
        import numpy as np
    except ImportError:
        pixels = mask.tobytes()
        return [list(map(bool, pixels[i:i + mask.width]))
                for i in range(0, len(pixels), mask.width)]
    return np.asarray(mask, dtype=bool)


def extract_foreground_mask(
    image_path: str | Path, size: tuple[int, int] | None = None, alpha_thresh: int = 16,
    luma_delta: float = 16.0,
) -> tuple[Any, bool, int, int]:
    mask, transparent = _foreground_image(image_path, alpha_thresh, luma_delta)
    mask = _fit_mask(mask, size)
    return _mask_rows(mask), transparent, mask.width, mask.height


def _mask_counts(mask_a, mask_b) -> tuple[int, int]:
    if not len(mask_a) or not len(mask_b):
        populated = mask_a if len(mask_a) else mask_b
        return 0, sum(bool(pixel) for row in populated for pixel in row)
    try:
        import numpy as np
    except ImportError:
        intersection = union = 0
        for row_a, row_b in zip(mask_a, mask_b, strict=True):
            for a, b in zip(row_a, row_b, strict=True):
                intersection += bool(a and b)
                union += bool(a or b)
        return intersection, union
    a, b = np.asarray(mask_a, dtype=bool), np.asarray(mask_b, dtype=bool)
    if a.shape != b.shape:
        raise ValueError("Masks must have the same dimensions")
    return int(np.count_nonzero(a & b)), int(np.count_nonzero(a | b))


def compute_mask_iou(mask_a, mask_b) -> float:
    intersection, union = _mask_counts(mask_a, mask_b)
    return intersection / union if union else 1.0


def compute_mirror_diff(mask, axis: str = "lr") -> float:
    if axis not in ("lr", "tb"):
        raise ValueError("mirror axis must be lr or tb")
    if axis == "tb":
        flipped = mask[::-1]
    elif getattr(mask, "ndim", None) == 2:
        flipped = mask[:, ::-1]
    else:
        flipped = [row[::-1] for row in mask]
    intersection, union = _mask_counts(mask, flipped)
    return (union - intersection) / union if union else 0.0


def render_silhouette_diff_image(
    oracle_path: str | Path, candidate_path: str | Path, width: int, height: int,
) -> tuple["Image.Image", float]:
    from PIL import Image, ImageChops, ImageFilter, ImageOps

    size = (width, height)
    oracle = _fit_mask(_foreground_image(oracle_path)[0], size)
    candidate = _fit_mask(_foreground_image(candidate_path)[0], size)
    iou = compute_mask_iou(_mask_rows(oracle), _mask_rows(candidate))

    def contour(mask: Image.Image) -> Image.Image:
        padded = ImageOps.expand(mask, border=1, fill=0)
        interior = padded.filter(ImageFilter.MinFilter(3)).crop((1, 1, width + 1, height + 1))
        return ImageChops.subtract(mask, interior)

    overlay = Image.new("RGB", size, "#0B0D10")
    overlap = ImageChops.darker(oracle, candidate)
    overlay.paste("#34D399", mask=overlap.point(lambda v: v * 0.18))
    a, b = contour(oracle), contour(candidate)
    overlay.paste("#00D4FF", mask=a)
    overlay.paste("#FF6B00", mask=b)
    overlay.paste("#34D399", mask=ImageChops.darker(a, b))
    return overlay, iou


def compute_border_alpha_metrics(image_path: str | Path, border_px: int = 2) -> dict[str, Any]:
    """Report the fraction of border pixels with nonzero alpha for transparent sprites."""
    from PIL import Image

    with Image.open(image_path) as image:
        has_alpha = "A" in image.getbands()
        alpha = image.getchannel("A") if has_alpha else None
        transparent = alpha is not None and alpha.getextrema()[0] < 255
        border = _border_bytes(alpha, border_px) if has_alpha else b""
    return {
        "has_alpha": has_alpha,
        "is_transparent": transparent,
        "border_alpha_clip": (len(border) - border.count(0)) / len(border) if transparent else 0.0,
        "border_alpha_max": max(border, default=0),
    }


def compute_r_front_metrics(
    video_telemetry: dict[str, Any], decel_tol: float = 0.15,
) -> dict[str, Any]:
    summary = video_telemetry.get("summary", {})
    curve = sorted((t, r) for t, r in summary.get("r_t_curve_px", []) if t >= 0)
    offsets = [t for t, _ in curve]
    radii = [r for _, r in curve]
    # Uniform samples can miss t0. Use the first measured post-peak radius as baseline.
    ratio = summary.get("r_t_expansion_ratio", 0.0)
    if radii and radii[0] > 0:
        ratio = max(radii) / radii[0]
    linearity = None
    if len(curve) >= 3 and len(set(offsets)) > 1 and len(set(radii)) > 1:
        linearity = correlation(offsets, radii)
    drops = [(a - b) / max(a, 1e-6) for a, b in zip(radii, radii[1:])]
    return {
        "r_t_expansion_ratio": ratio,
        "r_linearity": linearity,
        "max_decel_drop": max([0.0, *drops]),
        "decel_drop_count": sum(drop > decel_tol for drop in drops),
    }


def analyze_candidate_telemetry(
    image_paths: Sequence[str | Path], *,
    video_telemetry: dict[str, Any] | None = None,
    oracle_path: str | Path | None = None,
    mirror_axis: str | None = None,
    border_alpha_max: float | None = None,
    shadow_p05_max: float | None = None,
    min_peak_luma: float | None = None,
    min_r_expansion: float | None = None,
    max_r_decel_drop: float | None = None,
    min_silhouette_iou: float | None = None,
    max_mirror_diff: float | None = None,
) -> dict[str, Any]:
    """Gate luminance and expansion across the sequence and shape at its worst frame."""
    if mirror_axis not in (None, "lr", "tb"):
        raise ValueError("mirror axis must be lr or tb")
    oracle = None
    size = None
    if oracle_path and is_image(oracle_path):
        oracle, _, width, height = extract_foreground_mask(oracle_path)
        size = (width, height)
    frames = []
    for path in image_paths:
        frame = {
            "image_path": str(path),
            **analyze_frame_telemetry(path),
            **compute_border_alpha_metrics(path),
        }
        if oracle is not None or mirror_axis:
            mask, _ = _foreground_image(path)
            if mirror_axis:
                # Measure at native resolution so letterboxing cannot introduce asymmetry.
                frame["mirror_diff"] = compute_mirror_diff(_mask_rows(mask), mirror_axis)
            if oracle is not None:
                frame["silhouette_iou"] = compute_mask_iou(oracle, _mask_rows(_fit_mask(mask, size)))
        frames.append(frame)

    sprites = [f for f in frames if f["is_transparent"]]
    video_summary = (video_telemetry or {}).get("summary", {})
    summary: dict[str, Any] = {
        "max_peak_luma": max(
            (f["peak_luma"] for f in frames), default=video_summary.get("max_peak_luma")
        ),
        "median_shadow_p05": (
            median(f["shadow_p05"] for f in frames) if frames else video_summary.get("median_shadow_p05")
        ),
        "max_border_alpha_clip": max((f["border_alpha_clip"] for f in sprites), default=0.0),
    }
    if frames and oracle is not None:
        summary["silhouette_iou"] = min(f["silhouette_iou"] for f in frames)
    if frames and mirror_axis:
        summary["mirror_axis"] = mirror_axis
        summary["mirror_diff"] = max(f["mirror_diff"] for f in frames)
    if video_telemetry is not None:
        summary["r_front"] = compute_r_front_metrics(
            video_telemetry, decel_tol=0.15 if max_r_decel_drop is None else max_r_decel_drop
        )

    violations = []
    front = summary.get("r_front", {})
    for name, minimum, maximum in (
        ("max_border_alpha_clip", None, border_alpha_max if sprites else None),
        ("median_shadow_p05", None, shadow_p05_max),
        ("max_peak_luma", min_peak_luma, None),
        ("r_t_expansion_ratio", min_r_expansion, None),
        ("max_decel_drop", None, max_r_decel_drop),
        ("silhouette_iou", min_silhouette_iou, None),
        ("mirror_diff", None, max_mirror_diff),
    ):
        if minimum is None and maximum is None:
            continue
        value = summary.get(name, front.get(name))
        if value is None or not math.isfinite(value):
            violations.append(f"{name} unavailable for configured threshold")
        elif minimum is not None and value < minimum:
            violations.append(f"{name} {value:g} below minimum {minimum:g}")
        elif maximum is not None and value > maximum:
            violations.append(f"{name} {value:g} exceeds maximum {maximum:g}")
    return {"pass": not violations, "violations": violations, "frames": frames, "summary": summary}


def extract_video_keyframes_with_telemetry(
    video_path: str | Path,
    out_dir: str | Path,
    frames: int = 6,
    sampling: str = "uniform",
) -> tuple[list[Path], dict[str, Any]]:
    if sampling not in SAMPLING_MODES:
        raise ValueError(f"Unsupported sampling mode: {sampling}")
    resolved = Path(video_path).resolve()
    scan = scan_video_luma_transients(resolved)
    info = scan["info"]
    total_frames = scan["total_frames"]
    peak_frame_idx = scan["peak_frame_idx"]
    fps = info["fps"]

    if sampling == "event-log":
        indices = compute_event_log_indices(peak_frame_idx, total_frames)
        outputs = extract_video_frames_by_indices(resolved, out_dir, indices)
    else:
        outputs = extract_video_keyframes(resolved, out_dir, frames)
        if frames == 1:
            indices = [0]
        else:
            indices = [
                min(total_frames - 1, int(round((i + 0.5) * total_frames / frames)))
                for i in range(frames)
            ]

    sampled_records: list[dict[str, Any]] = []
    for frame_idx, image_path in zip(indices, outputs):
        metrics = analyze_frame_telemetry(image_path)
        sampled_records.append(
            {
                "frame_idx": int(frame_idx),
                "t_sec": round(frame_idx / fps, 4) if fps > 0 else 0.0,
                "offset_from_peak": int(frame_idx - peak_frame_idx),
                "image_path": str(image_path),
                **metrics,
            }
        )

    shadows = sorted(r["shadow_p05"] for r in sampled_records)
    median_shadow = _percentile_sorted(shadows, 50.0) if shadows else 0.0
    post_peak = [r for r in sampled_records if r["offset_from_peak"] >= 0]
    peak_rec = next((r for r in sampled_records if r["frame_idx"] == peak_frame_idx), None)
    r_peak = peak_rec["bright_radius_px"] if peak_rec else 0.0
    r_max_post = max((r["bright_radius_px"] for r in post_peak), default=0.0)
    r_ratio = round(r_max_post / r_peak, 3) if r_peak > 0.0 else 0.0

    telemetry = {
        "video_path": str(resolved),
        "video_sha256": sha256_file(resolved),
        "sampling_mode": sampling,
        "fps": fps,
        "width": info["width"],
        "height": info["height"],
        "duration_s": info["duration"],
        "total_frames": total_frames,
        "peak_frame_idx": peak_frame_idx,
        "peak_transient_score": scan["peak_transient_score"],
        "sampled_frame_indices": [int(i) for i in indices],
        "sampled_frames": sampled_records,
        "summary": {
            "max_peak_luma": round(max((r["peak_luma"] for r in sampled_records), default=0.0), 3),
            "peak_clip_pct_250": round(
                max((r["clip_pct_250"] for r in sampled_records), default=0.0), 4
            ),
            "median_shadow_p05": round(median_shadow, 3),
            "r_t_curve_px": [
                [r["offset_from_peak"], r["bright_radius_px"]] for r in sampled_records
            ],
            "r_t_expansion_ratio": r_ratio,
            "blackbody_rgb_curve": [
                [r["offset_from_peak"], r["dominant_kelvin_rgb"]] for r in sampled_records
            ],
        },
    }
    return outputs, telemetry


def compose_keyframe_strip(
    telemetry: dict[str, Any],
    out_path: str | Path,
    title: str | None = None,
    cell_width: int = 320,
    cell_height: int = 180,
) -> Path:
    """Render a horizontal contact strip PNG with per-frame offset, luma, and r(t) badges."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    output = assert_not_oracle_output(out_path, "strip")
    frames = telemetry.get("sampled_frames") or []
    if not frames:
        raise ValueError("telemetry contains no sampled_frames")

    bg = "#0B0D10"
    panel = "#12161C"
    border = "#1E242D"
    accent = "#F59E0B"
    text_color = "#E6ECF2"
    muted = "#94A3B8"
    gap = 8
    header_h = 34 if title else 0
    footer_h = 34
    n = len(frames)
    total_w = gap + n * (cell_width + gap)
    total_h = header_h + gap + cell_height + footer_h + gap

    canvas = Image.new("RGB", (total_w, total_h), bg)
    draw = ImageDraw.Draw(canvas)

    def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        try:
            return ImageFont.load_default(size=size)
        except (TypeError, OSError):
            return ImageFont.load_default()

    if title:
        draw.rectangle((0, 0, total_w - 1, header_h - 1), fill=panel)
        summary = telemetry.get("summary") or {}
        meta = (
            f"t0=f{telemetry['peak_frame_idx']:03d} | "
            f"clip250={summary.get('peak_clip_pct_250', 0):.2f}% | "
            f"p05={summary.get('median_shadow_p05', 0):.1f} | "
            f"r_exp={summary.get('r_t_expansion_ratio', 0):.2f}x"
        )
        draw.text((10, 9), f"{title}   [{meta}]", font=_font(15), fill=text_color)

    y0 = header_h + gap
    for i, rec in enumerate(frames):
        x0 = gap + i * (cell_width + gap)
        is_peak = rec["offset_from_peak"] == 0
        with Image.open(rec["image_path"]) as src:
            fitted = ImageOps.contain(
                ImageOps.exif_transpose(src).convert("RGB"),
                (cell_width - 2, cell_height - 2),
                Image.Resampling.LANCZOS,
            )
            px = x0 + (cell_width - fitted.width) // 2
            py = y0 + (cell_height - fitted.height) // 2
            draw.rectangle((x0, y0, x0 + cell_width - 1, y0 + cell_height - 1), fill="#000000")
            canvas.paste(fitted, (px, py))

        outline_col = accent if is_peak else border
        draw.rectangle(
            (x0, y0, x0 + cell_width - 1, y0 + cell_height - 1),
            outline=outline_col,
            width=2 if is_peak else 1,
        )
        off = rec["offset_from_peak"]
        off_str = "t0" if off == 0 else f"t0{off:+d}"
        badge_text = f"f{rec['frame_idx']:03d} ({off_str})"
        draw.rectangle((x0 + 4, y0 + 4, x0 + 114, y0 + 22), fill=panel, outline=outline_col)
        draw.text(
            (x0 + 8, y0 + 7),
            badge_text,
            font=_font(11),
            fill=accent if is_peak else text_color,
        )

        fy = y0 + cell_height + 2
        draw.rectangle((x0, fy, x0 + cell_width - 1, fy + footer_h - 2), fill=panel, outline=border)
        kr, kg, kb = rec["dominant_kelvin_rgb"]
        scale = 255.0 / max(kr, kg, kb, 1e-6) if max(kr, kg, kb) > 0 else 0.0
        swatch = (int(kr * scale), int(kg * scale), int(kb * scale))
        draw.rectangle((x0 + 6, fy + 6, x0 + 22, fy + footer_h - 8), fill=swatch, outline=border)
        info_line = (
            f"Ymax:{rec['peak_luma']:.0f} p05:{rec['shadow_p05']:.0f} "
            f"r:{rec['bright_radius_px']:.0f}px"
        )
        draw.text((x0 + 28, fy + 9), info_line, font=_font(11), fill=muted)

    output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output, format="PNG")
    return output


def extract_video_keyframes(video_path: str | Path, out_dir: str | Path, frames: int = 6) -> list[Path]:
    if frames < 1:
        raise ValueError("frames must be positive")
    directory = assert_not_oracle_output(out_dir, "keyframe directory")
    outputs = [
        assert_not_oracle_output(directory / f"frame_{i:02d}.png") for i in range(1, frames + 1)
    ]
    duration = probe_video_duration(video_path)
    directory.mkdir(parents=True, exist_ok=True)
    # Pad the last sample for short clips. Stage fresh files so stale frames cannot mask failure.
    filters = (
        f"setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={duration},fps={frames / duration}"
    )
    with TemporaryDirectory(dir=directory) as temp:
        cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(Path(video_path).resolve()),
               "-vf", filters, "-frames:v", str(frames), "frame_%02d.png"]
        result = subprocess.run(cmd, cwd=temp, capture_output=True, text=True)
        if result.returncode or not all((Path(temp) / p.name).is_file() for p in outputs):
            raise RuntimeError(f"ffmpeg failed to extract {frames} frames: {result.stderr.strip()}")
        for path in outputs:
            (Path(temp) / path.name).replace(path)
    return outputs


def write_json(path: str | Path, data: dict[str, Any]) -> Path:
    output = assert_not_oracle_output(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
    output.write_text(content + "\n", encoding="utf-8")
    return output


def load_json(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return data


def is_video(path: str | Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTS


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS
