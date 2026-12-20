#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow"]
# ///
"""Check modular GLB geometry, sockets, LODs, and measured frame cost without Blender."""

import argparse
import itertools
import json
import math
import struct
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    analyze_candidate_telemetry,
    check_media_output,
    load_json,
    write_json,
)

IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
AXES = range(3)
INDEX_FORMATS = {5121: "<B", 5123: "<H", 5125: "<I"}


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument("--mode", choices=("chassis", "module"), required=True)
    parser.add_argument("--glb", type=Path, required=True)
    parser.add_argument("--lod1", type=Path)
    parser.add_argument("--lod2", type=Path)
    parser.add_argument("--sockets-spec", type=Path)
    parser.add_argument("--envelope", metavar="WxHxD_m")
    parser.add_argument("--max-lod0-tris", type=int, default=250000, help="Triangle limit")
    parser.add_argument("--fps-target", type=float, default=120.0, help="Minimum average FPS")
    parser.add_argument("--metrics-json", type=Path)
    parser.add_argument("--telemetry-image", type=Path, action="append", default=[])
    parser.add_argument("--oracle-image", type=Path, default=None)
    parser.add_argument("--image-mirror-check", choices=("lr", "tb"), default=None)
    parser.add_argument("--border-alpha-max", type=float, default=None)
    parser.add_argument("--shadow-p05-max", type=float, default=None)
    parser.add_argument("--min-peak-luma", type=float, default=None)
    parser.add_argument("--min-silhouette-iou", type=float, default=None)
    parser.add_argument("--max-mirror-diff", type=float, default=None)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pivot-tol", type=float, default=0.05, help="Pivot tolerance in meters")
    parser.add_argument(
        "--min-socket-sep", type=float, default=0.01, help="Socket spacing in meters"
    )
    parser.add_argument(
        "--lod1-ratio", type=float, default=0.30, help="Max fraction of LOD0 triangles"
    )
    parser.add_argument(
        "--lod2-ratio", type=float, default=0.08, help="Max fraction of LOD0 triangles"
    )
    parser.add_argument(
        "--bbox-drift-tol", type=float, default=0.05, help="Relative bounds tolerance"
    )
    parser.add_argument(
        "--check-symmetry", choices=("x", "z"), default=None,
        help="Check bilateral symmetry across the world x=0 or z=0 plane",
    )
    parser.add_argument(
        "--symmetry-tol", type=float, default=0.03,
        help="Relative imbalance tolerance (lateral distances use the full bbox span)",
    )
    parser.add_argument("--max-materials", type=int, default=16, help="Material limit per LOD")
    return parser.parse_args()


def finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def vector(values: list, length: int, label: str) -> list:
    if not isinstance(values, list) or len(values) != length or not all(map(finite, values)):
        raise ValueError(f"Expected {length} finite numbers for {label}")
    return values


def uint(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Expected a non-negative integer index, offset or count")
    return value


def read_glb(path: Path) -> tuple[dict, memoryview]:
    data = memoryview(path.read_bytes())
    if len(data) < 12:
        raise ValueError("Truncated GLB header")
    magic, version, length = struct.unpack_from("<4sII", data)
    if magic != b"glTF" or version != 2 or length != len(data):
        raise ValueError("Invalid GLB magic, version or length")
    chunks = {}
    offset = 12
    while offset < length:
        if length - offset < 8:
            raise ValueError("Truncated GLB chunk header")
        size, tag = struct.unpack_from("<I4s", data, offset)
        offset += 8
        if size % 4 or offset + size > length:
            raise ValueError("Invalid or truncated GLB chunk")
        if offset == 20 and tag != b"JSON":
            raise ValueError("Expected JSON as first GLB chunk")
        if tag in (b"JSON", b"BIN\0"):
            if tag in chunks:
                raise ValueError("Duplicate GLB chunk")
            chunks[tag] = data[offset : offset + size]
        offset += size
    if b"JSON" not in chunks:
        raise ValueError("Missing GLB JSON chunk")
    doc = json.loads(bytes(chunks[b"JSON"]).decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("asset", {}).get("version") != "2.0":
        raise ValueError("Expected a glTF 2.0 asset")
    binary = chunks.get(b"BIN\0", memoryview(b""))
    if doc.get("buffers") and "uri" not in doc["buffers"][0]:
        declared = uint(doc["buffers"][0]["byteLength"])
        if not 0 <= len(binary) - declared <= 3:
            raise ValueError("GLB BIN length does not match buffer")
        binary = binary[:declared]
    return doc, binary


def local_matrix(node: dict) -> list:
    if "matrix" in node:
        return vector(node["matrix"], 16, "matrix")
    translation = vector(node.get("translation", [0, 0, 0]), 3, "translation")
    sx, sy, sz = vector(node.get("scale", [1, 1, 1]), 3, "scale")
    rotation = vector(node.get("rotation", [0, 0, 0, 1]), 4, "rotation")
    norm = math.hypot(*rotation)
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid rotation quaternion")
    x, y, z, w = (v / norm for v in rotation)
    # Column-major T * R * S, with one scale per basis vector.
    return [
        sx * (1 - 2 * (y * y + z * z)),
        sx * 2 * (x * y + z * w),
        sx * 2 * (x * z - y * w),
        0,
        sy * 2 * (x * y - z * w),
        sy * (1 - 2 * (x * x + z * z)),
        sy * 2 * (y * z + x * w),
        0,
        sz * 2 * (x * z + y * w),
        sz * 2 * (y * z - x * w),
        sz * (1 - 2 * (x * x + y * y)),
        0,
        *translation,
        1,
    ]


def world_nodes(doc: dict):
    nodes = doc["nodes"]
    if doc.get("scenes"):
        roots = doc["scenes"][uint(doc.get("scene", 0))].get("nodes", [])
    else:
        children = {uint(i) for node in nodes for i in node.get("children", [])}
        roots = [i for i in range(len(nodes)) if i not in children]
    visited = set()

    def visit(index: int, parent: list):
        node = nodes[uint(index)]
        if index in visited:
            raise ValueError("Cycle or repeated node in scene graph")
        visited.add(index)
        local = local_matrix(node)
        world = [
            sum(parent[k * 4 + row] * local[col * 4 + k] for k in range(4))
            for col in range(4)
            for row in range(4)
        ]
        yield node, vector(world, 16, "world transform")
        for child in node.get("children", []):
            yield from visit(child, world)

    for root in roots:
        yield from visit(root, IDENTITY)
    if not doc.get("scenes") and len(visited) != len(nodes):
        raise ValueError("Cycle in scene graph")


def accessor_span(
    doc: dict, binary: memoryview, accessor: dict, components: int
) -> tuple[int, int]:
    view = doc["bufferViews"][uint(accessor["bufferView"])]
    buffer = uint(view.get("buffer", 0))
    if buffer != 0 or (doc.get("buffers") and "uri" in doc["buffers"][0]):
        raise ValueError("Expected an embedded GLB buffer")
    width = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}[accessor["componentType"]]
    size = components * width
    start = uint(view.get("byteOffset", 0))
    end = start + uint(view["byteLength"])
    offset = start + uint(accessor.get("byteOffset", 0))
    stride = uint(view.get("byteStride", size))
    count = uint(accessor["count"])
    if (
        stride < size
        or stride % width
        or offset % width
        or end > len(binary)
        or offset + (count - 1) * stride + size > end
    ):
        raise ValueError("Accessor outside or misaligned in BIN buffer view")
    return offset, stride


def position_bounds(doc: dict, binary: memoryview, accessor: dict) -> tuple[list, list]:
    count = uint(accessor["count"])
    if count == 0 or accessor.get("type") != "VEC3":
        raise ValueError("Expected non-empty VEC3 POSITION accessor")
    span = accessor_span(doc, binary, accessor, 3) if "bufferView" in accessor else None
    if "min" in accessor and "max" in accessor:
        low = vector(accessor["min"], 3, "POSITION min")
        high = vector(accessor["max"], 3, "POSITION max")
        if any(a > b for a, b in zip(low, high)):
            raise ValueError("Inverted POSITION bounds")
        return low, high

    if not span or accessor["componentType"] != 5126 or "sparse" in accessor:
        raise ValueError("Missing bounds require dense float32 POSITION in the BIN chunk")
    offset, stride = span
    low, high = [math.inf] * 3, [-math.inf] * 3
    for i in range(count):
        point = struct.unpack_from("<3f", binary, offset + i * stride)
        if not all(map(math.isfinite, point)):
            raise ValueError("Non-finite POSITION")
        for axis in AXES:
            low[axis] = min(low[axis], point[axis])
            high[axis] = max(high[axis], point[axis])
    return low, high


def inspect_glb(path: Path, *, allow_unsupported_indices: bool = False) -> tuple[dict, dict]:
    doc, binary = read_glb(path)
    low, high = [math.inf] * 3, [-math.inf] * 3
    triangles = 0
    positions = {}
    cached_bounds = {}
    for node, world in world_nodes(doc):
        if node.get("name"):
            positions.setdefault(node["name"], []).append(world[12:15])
        if "mesh" not in node:
            continue
        mesh = doc["meshes"][uint(node["mesh"])]
        for primitive in mesh["primitives"]:
            index = uint(primitive["attributes"]["POSITION"])
            if index not in cached_bounds:
                cached_bounds[index] = position_bounds(doc, binary, doc["accessors"][index])
            minimum, maximum = cached_bounds[index]
            for corner in itertools.product(*zip(minimum, maximum)):
                for axis in AXES:
                    value = world[12 + axis] + sum(world[4 * k + axis] * corner[k] for k in AXES)
                    if not finite(value):
                        raise ValueError("Non-finite world bounds")
                    low[axis] = min(low[axis], value)
                    high[axis] = max(high[axis], value)
            accessor = doc["accessors"][uint(primitive.get("indices", index))]
            if "indices" in primitive and "bufferView" in accessor:
                if not allow_unsupported_indices or accessor.get("componentType") in INDEX_FORMATS:
                    accessor_span(doc, binary, accessor, 1)
            count = uint(accessor["count"])
            mode = uint(primitive.get("mode", 4))
            if mode == 4:
                triangles += count // 3
            elif mode in (5, 6):
                triangles += max(0, count - 2)
            elif mode > 6:
                raise ValueError("Invalid primitive mode")
    if not cached_bounds:
        raise ValueError("No referenced mesh geometry in scene")
    size = vector([b - a for a, b in zip(low, high)], 3, "world extents")
    center = vector([a + s / 2 for a, s in zip(low, size)], 3, "world center")
    materials = doc.get("materials", [])
    names = Counter(m["name"] for m in materials if m.get("name"))
    return {
        "path": str(path),
        "triangles": triangles,
        "material_count": len(materials),
        "duplicate_material_names": sorted(n for n, count in names.items() if count > 1),
        "min": low,
        "max": high,
        "size": size,
        "center": center,
    }, positions


def symmetry_meshes(doc: dict, binary: memoryview, axis: str):
    """Yield each primitive in (symmetry, longitudinal, up) world coordinates."""
    order = (0, 2, 1) if axis == "x" else (2, 0, 1)
    for node, world in world_nodes(doc):
        if "mesh" not in node:
            continue
        for primitive in doc["meshes"][uint(node["mesh"])]["primitives"]:
            accessor = doc["accessors"][uint(primitive["attributes"]["POSITION"])]
            if (
                accessor.get("componentType") != 5126
                or accessor.get("type") != "VEC3"
                or "sparse" in accessor
                or "bufferView" not in accessor
            ):
                raise ValueError("Symmetry requires dense float32 VEC3 POSITION with a bufferView")
            offset, stride = accessor_span(doc, binary, accessor, 3)
            vertices = []
            for i in range(uint(accessor["count"])):
                x, y, z = struct.unpack_from("<3f", binary, offset + i * stride)
                point = tuple(
                    world[12 + j] + (world[j] * x + world[4 + j] * y + world[8 + j] * z)
                    for j in order
                )
                if not all(map(math.isfinite, point)):
                    raise ValueError("Non-finite world POSITION")
                vertices.append(point)
            yield primitive, vertices


def symmetry_triangles(doc: dict, binary: memoryview, primitive: dict, vertices: list):
    mode = primitive.get("mode", 4)
    if mode not in (4, 5, 6):
        return
    points = iter(vertices)
    if "indices" in primitive:
        accessor = doc["accessors"][uint(primitive["indices"])]
        fmt = INDEX_FORMATS.get(accessor.get("componentType"))
        if not fmt or "bufferView" not in accessor or "sparse" in accessor:
            return
        offset, stride = accessor_span(doc, binary, accessor, 1)
        points = (
            vertices[struct.unpack_from(fmt, binary, offset + i * stride)[0]]
            for i in range(uint(accessor["count"]))
        )
    if mode == 4:
        yield from zip(points, points, points)
        return
    # Winding does not affect area. Keep the first point fixed for fans.
    a, b = next(points, None), next(points, None)
    for c in points:
        yield a, b, c
        if mode == 5:
            a = b
        b = c


def triangle_area(a: tuple, b: tuple, c: tuple) -> float:
    x, y, z = (b[i] - a[i] for i in AXES)
    u, v, w = (c[i] - a[i] for i in AXES)
    return 0.5 * math.hypot(y * w - z * v, z * u - x * w, x * v - y * u)


def symmetry_side(points: list, area: float) -> dict:
    if not math.isfinite(area):
        raise ValueError("Non-finite world surface area")
    count = len(points)
    return {
        "count": count,
        "max_extent": max((abs(p[0]) for p in points), default=0.0),
        "centroid_sym": math.fsum(abs(p[0]) for p in points) / count if count else 0.0,
        "centroid_long": math.fsum(p[1] for p in points) / count if count else 0.0,
        "centroid_up": math.fsum(p[2] for p in points) / count if count else 0.0,
        "surface_area": area,
    }


def check_symmetry(path: Path, axis: str, tol: float, report: dict) -> None:
    doc, binary = read_glb(path)
    meshes = list(symmetry_meshes(doc, binary, axis))
    vertices = [point for _, points in meshes for point in points]
    min_sym, min_long, min_up = [min(p[i] for p in vertices) for i in AXES]
    max_sym, max_long, max_up = [max(p[i] for p in vertices) for i in AXES]
    span, long_span, up_span = vector(
        [max_sym - min_sym, max_long - min_long, max_up - min_up], 3, "symmetry spans"
    )
    long_axis = "z" if axis == "x" else "x"
    offset = abs(min_sym + max_sym)
    if span <= 1e-6:
        ratio = 0.0 if offset <= 1e-6 else math.inf
    else:
        ratio = offset / span
    slices = {}
    report["checks"]["symmetry"] = {
        "axis": axis,
        "longitudinal_axis": long_axis,
        "tol": tol,
        "bbox_center_offset_ratio": ratio if math.isfinite(ratio) else None,
        "slices": slices,
    }
    if ratio > tol and not math.isclose(ratio, tol, rel_tol=1e-12):
        report["violations"].append(
            f"Symmetry {axis} bbox center offset ratio {ratio:g} exceeds tolerance {tol:g} "
            f"for {axis} bounds [{min_sym:g}, {max_sym:g}]"
        )

    labels = ("aft", "mid", "bow")
    edges = (min_long, min_long + long_span / 3, max_long - long_span / 3, max_long)
    eps = max(1e-6, span * 1e-4)

    def slice_index(longitudinal: float) -> int:
        if long_span <= 1e-6:
            return 1
        return int(longitudinal >= edges[1]) + int(longitudinal >= edges[2])

    sides = [([], []) for _ in labels]
    areas = [[0.0, 0.0] for _ in labels]
    for point in vertices:
        s, longitudinal, _ = point
        if abs(s) > eps:
            sides[slice_index(longitudinal)][s > 0].append(point)
    for primitive, points in meshes:
        for a, b, c in symmetry_triangles(doc, binary, primitive, points):
            s = (a[0] + b[0] + c[0]) / 3
            if abs(s) > eps:
                longitudinal = (a[1] + b[1] + c[1]) / 3
                areas[slice_index(longitudinal)][s > 0] += triangle_area(a, b, c)

    for i, label in enumerate(labels):
        neg, pos = (symmetry_side(points, area) for points, area in zip(sides[i], areas[i]))
        low, high = edges[i : i + 2]
        stats = {"range": [low, high], "neg": neg, "pos": pos}
        slices[label] = stats
        scales = {
            "count": neg["count"] + pos["count"],
            "max_extent": max(span, 1e-6),
            "centroid_sym": max(span, 1e-6),
            "surface_area": neg["surface_area"] + pos["surface_area"],
        }
        if neg["count"] and pos["count"]:
            if up_span > 1e-6:
                scales["centroid_up"] = up_span
            if long_span > 1e-6:
                scales["centroid_long"] = long_span
        for key, scale in scales.items():
            metric = f"{key}_imbalance"
            value = abs(neg[key] - pos[key]) / scale if scale else 0.0
            stats[metric] = value
            if value > tol and not math.isclose(value, tol, rel_tol=1e-12):
                report["violations"].append(
                    f"Symmetry {axis} {label} {long_axis}=[{low:g}, {high:g}] "
                    f"{metric} {value:g} exceeds tolerance {tol:g} "
                    f"(neg={neg[key]:g}, pos={pos[key]:g})"
                )


def required_sockets(path: Path | None, positions: dict) -> list[str]:
    if path is None:
        return sorted(name for name in positions if name.startswith("socket_"))
    entries = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(entries, dict):
        entries = entries.get("required_sockets", entries.get("sockets"))
    if not isinstance(entries, list):
        raise ValueError("Expected a list of required sockets")
    names = [e.get("name") if isinstance(e, dict) else e for e in entries]
    if not all(isinstance(n, str) and n.strip() for n in names):
        raise ValueError("Invalid socket name")
    return list(dict.fromkeys(names))


def check_sockets(args: argparse.Namespace, positions: dict, report: dict) -> None:
    sockets = report["sockets"]
    for name in required_sockets(args.sockets_spec, positions):
        points = positions.get(name, [])
        if not points:
            report["violations"].append(f"Missing socket: {name}")
        elif len(points) > 1:
            report["violations"].append(f"Ambiguous socket: {name}")
        else:
            sockets[name] = points[0]
    for a, b in itertools.combinations(sockets, 2):
        distance = math.dist(sockets[a], sockets[b])
        if not finite(distance) or not distance or distance < args.min_socket_sep:
            report["violations"].append(f"Invalid socket separation: {a}, {b} ({distance:g} m)")


def check_module(args: argparse.Namespace, base: dict, report: dict) -> None:
    distance = math.hypot(*(max(a, -b, 0) for a, b in zip(base["min"], base["max"])))
    if not finite(distance):
        raise ValueError("Non-finite pivot distance")
    report["checks"]["pivot_distance_m"] = distance
    if distance > args.pivot_tol:
        report["violations"].append(f"Pivot distance {distance:g} m exceeds {args.pivot_tol:g} m")
    if args.envelope is not None:
        envelope = [float(v) for v in args.envelope.lower().removesuffix("m").split("x")]
        if len(envelope) != 3 or not all(finite(v) and v > 0 for v in envelope):
            raise ValueError("Expected three positive finite envelope dimensions")
        report["checks"]["envelope_m"] = envelope
        if any(s > limit + 1e-6 for s, limit in zip(base["size"], envelope)):
            report["violations"].append(f"Module exceeds envelope {args.envelope}")


def check_lods(args: argparse.Namespace, report: dict) -> None:
    lods = report["lods"]
    violations = report["violations"]
    base, positions = inspect_glb(args.glb, allow_unsupported_indices=bool(args.check_symmetry))
    lods["lod0"] = base
    if base["triangles"] > args.max_lod0_tris:
        violations.append(f"LOD0 triangles exceed budget of {args.max_lod0_tris}")
    if args.mode == "chassis":
        check_sockets(args, positions, report)
    else:
        check_module(args, base, report)
    previous = base["triangles"]
    for name, path, ratio in (
        ("lod1", args.lod1, args.lod1_ratio),
        ("lod2", args.lod2, args.lod2_ratio),
    ):
        if not path:
            continue
        lod, _ = inspect_glb(path)
        lods[name] = lod
        tris = lod["triangles"]
        if (name == "lod2" or previous > 0) and tris >= previous:
            violations.append(f"{name.upper()} triangles must be less than the previous LOD")
        if tris > ratio * base["triangles"]:
            violations.append(f"{name.upper()} triangle ratio exceeds {ratio:g} of LOD0")
        previous = tris
        drift = [abs(s - b) / max(b, 1e-6) for s, b in zip(lod["size"], base["size"])]
        shift = math.dist(lod["center"], base["center"]) / max(max(base["size"]), 1e-6)
        if not all(map(finite, [*drift, shift])):
            raise ValueError("Non-finite bounds drift")
        lod.update(extent_drift=drift, center_shift=shift)
        # Subtracting nearly equal extents can round exact 5% drift above the limit.
        worst = max(*drift, shift)
        if worst > args.bbox_drift_tol and not math.isclose(
            worst, args.bbox_drift_tol, rel_tol=1e-12
        ):
            violations.append(f"{name.upper()} bounding box drift exceeds {args.bbox_drift_tol:g}")
    for name, lod in lods.items():
        if lod["material_count"] > min(base["material_count"], args.max_materials):
            violations.append(f"{name.upper()} material count exceeds LOD0 or --max-materials")
        for material in lod["duplicate_material_names"]:
            report["warnings"].append(f"{name.upper()} duplicate material name: {material}")


def check_performance(args: argparse.Namespace, report: dict) -> None:
    metrics = load_json(args.metrics_json)
    budget = 1000.0 / args.fps_target
    if not finite(budget):
        raise ValueError("Non-finite frame budget")
    performance = report["performance"]
    performance.update(fps_target=args.fps_target, frame_budget_ms=budget)
    if not {"gpu_avg_ms", "fps_avg"}.intersection(metrics):
        report["violations"].append("Metrics require gpu_avg_ms or fps_avg")
    for key in ("gpu_avg_ms", "fps_avg"):
        if key not in metrics:
            continue
        value = metrics[key]
        if not finite(value):
            report["violations"].append(f"{key} must be finite")
            continue
        performance[key] = value
        if key == "gpu_avg_ms" and not 0 <= value <= budget:
            report["violations"].append(f"gpu_avg_ms must be within 0 to {budget:g} ms")
        if key == "fps_avg" and value < args.fps_target:
            report["violations"].append(f"fps_avg must be at least {args.fps_target:g}")


def check_image_telemetry(args: argparse.Namespace, report: dict) -> None:
    fractions = ("border_alpha_max", "min_silhouette_iou", "max_mirror_diff")
    thresholds = {}
    for key in (*fractions, "shadow_p05_max", "min_peak_luma"):
        value = getattr(args, key)
        if value is None:
            continue
        if not finite(value) or value < 0 or (key in fractions and value > 1):
            raise ValueError(f"Invalid --{key.replace('_', '-')}")
        thresholds[key] = value
    result = analyze_candidate_telemetry(
        args.telemetry_image, oracle_path=args.oracle_image, mirror_axis=args.image_mirror_check,
        **thresholds,
    )
    report["checks"]["image_telemetry"] = result
    report["violations"].extend(result["violations"])


def main() -> int:
    args = arguments()
    report = {
        "pass": False,
        "mode": args.mode,
        "violations": [],
        "warnings": [],
        "checks": {},
        "lods": {},
        "sockets": {},
        "performance": {},
    }
    out = None
    try:
        if args.out:
            inputs = [args.glb, args.lod1, args.lod2, args.sockets_spec, args.metrics_json]
            inputs.extend([args.oracle_image, *args.telemetry_image])
            out = check_media_output(args.out, [p for p in inputs if p], "report")
        for key in (
            "max_lod0_tris",
            "max_materials",
            "pivot_tol",
            "min_socket_sep",
            "lod1_ratio",
            "lod2_ratio",
            "bbox_drift_tol",
            "fps_target",
        ):
            value = getattr(args, key)
            if not finite(value) or value < 0 or (key == "fps_target" and value == 0):
                raise ValueError(f"Invalid --{key.replace('_', '-')}")
            report["checks"][key] = value
        if not finite(args.symmetry_tol) or args.symmetry_tol < 0:
            raise ValueError("Invalid --symmetry-tol")
        check_lods(args, report)
        if args.check_symmetry:
            check_symmetry(args.glb, args.check_symmetry, args.symmetry_tol, report)
        if args.metrics_json:
            check_performance(args, report)
        if args.telemetry_image:
            check_image_telemetry(args, report)
    except (
        ImportError,
        OSError,
        ValueError,
        RuntimeError,
        LookupError,
        TypeError,
        AttributeError,
        OverflowError,
        struct.error,
    ) as exc:
        report["violations"].append(f"Invalid input: {exc}")
    report["pass"] = not report["violations"]
    if out:
        try:
            write_json(out, report)
        except (OSError, ValueError) as exc:
            report["violations"].append(f"Cannot write report: {exc}")
            report["pass"] = False
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(not report["pass"])


if __name__ == "__main__":
    sys.exit(main())
