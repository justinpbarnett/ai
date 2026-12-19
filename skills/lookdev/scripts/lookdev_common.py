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
from tempfile import TemporaryDirectory
from typing import Any

EMPTY_MCP_CONFIG = '{"mcpServers":{}}'
HANDOFF_MAX_BYTES = 16_384
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RECEIPT_KEYS = {"oracle_files", "oracle_digest", "keyframe_paths"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}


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
    return "\n".join([rubric["description"], *lines])


def _object(**fields: Any) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _array(items: dict[str, Any], **limits: int) -> dict[str, Any]:
    return dict(type="array", items=items, **limits)


def spec_json_schema(asset_type: str) -> dict[str, Any]:
    _rubric(asset_type)
    text = {"type": "string"}
    unit = {"type": "number", "minimum": 0, "maximum": 1}
    component = _object(name=text, proportion=text, placement=text, construction=text)
    material = _object(name=text, albedo_hex=dict(text, pattern="^#[0-9a-fA-F]{6}$"),
                       roughness=unit, metallic=unit, notes=text)
    return _object(
        asset_type=dict(text, enum=[asset_type]), summary=dict(text, minLength=1),
        silhouette_notes=text, structural_components=_array(component), materials=_array(material),
        lighting_and_color=text, motion_notes=_array(text), acceptance_checks=_array(text),
    )


def validate_schema(value: Any, schema: dict[str, Any], field: str) -> None:
    """Enforce the JSON schema subset used by lookdev."""
    match schema["type"]:
        case "object":
            properties = schema["properties"]
            if not isinstance(value, dict) or value.keys() != properties.keys():
                raise ValueError(f"{field} requires exactly {', '.join(properties)}")
            for name, rule in properties.items():
                validate_schema(value[name], rule, f"{field}.{name}")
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
    _rubric(selected)
    validate_spec_payload({k: v for k, v in data.items() if k not in RECEIPT_KEYS}, selected)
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
        top_deltas=_array(delta, maxItems=3), clay_findings=_array(text), notes=text,
    )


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
