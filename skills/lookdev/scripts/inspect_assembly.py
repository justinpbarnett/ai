#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Offline computational-geometry audit for exported GLB assemblies (no Blender required).

Checks welded connected shells, closed-shell winding/signed volume, physical contact
groups (detached/floating parts), coplanar same-facing Z-fighting overlap via
Sutherland-Hodgman 2D polygon clipping, and multi-LOD bounds parity + SHA-256 receipts.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_modular_asset import (  # noqa: E402
    INDEX_FORMATS,
    accessor_span,
    read_glb,
    uint,
    world_nodes,
)
from lookdev_common import write_json  # noqa: E402

Vec3 = tuple[float, float, float]


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(v: Vec3) -> tuple[Vec3, float]:
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if length <= 1e-12:
        return ((0.0, 0.0, 0.0), 0.0)
    return ((v[0] / length, v[1] / length, v[2] / length), length)


def _transform_point(m: list[float], p: Vec3) -> Vec3:
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _poly_area_2d(poly: list[tuple[float, float]]) -> float:
    return 0.5 * sum(
        poly[i - 1][0] * p[1] - p[0] * poly[i - 1][1] for i, p in enumerate(poly)
    )


def _clip_overlap_area_2d(
    subject: list[tuple[float, float]], clipper: list[tuple[float, float]]
) -> float:
    """Sutherland-Hodgman 2D convex polygon intersection area (CCW inputs)."""
    result = subject
    for i, v in enumerate(clipper):
        p0, p1 = clipper[i - 1]
        dx, dy = v[0] - p0, v[1] - p1
        out: list[tuple[float, float]] = []
        for j, p in enumerate(result):
            prev = result[j - 1]
            i1 = (p[1] - p1) * dx - (p[0] - p0) * dy
            i0 = (prev[1] - p1) * dx - (prev[0] - p0) * dy
            if (i1 > 0.0) != (i0 > 0.0):
                k = i0 / (i0 - i1)
                out.append((prev[0] + (p[0] - prev[0]) * k, prev[1] + (p[1] - prev[1]) * k))
            if i1 > 0.0:
                out.append(p)
        result = out
        if len(result) < 3:
            return 0.0
    return abs(_poly_area_2d(result))


def find_coplanar_overlaps(
    verts: list[Vec3],
    faces: list[tuple[int, int, int]],
    shell_ids: list[int],
    *,
    min_area: float = 1e-4,
    plane_tol: float = 1e-4,
    max_examples: int = 20,
) -> list[dict[str, Any]]:
    """Detect same-facing coplanar triangles across distinct shells with positive overlap area."""
    buckets: dict[tuple[float, float, float, float], list[tuple[int, list[tuple[float, float]], tuple[float, float, float, float]]]] = collections.defaultdict(list)
    found: list[tuple[float, dict[str, Any]]] = []

    for fi, (i0, i1, i2) in enumerate(faces):
        p0, p1, p2 = verts[i0], verts[i1], verts[i2]
        n, area2 = _norm(_cross(_sub(p1, p0), _sub(p2, p0)))
        if area2 <= 1e-9:
            continue
        d = _dot(n, p0)
        # Canonicalize projection axes from the rounded bucket key so faces on a
        # numerically ambiguous 45-degree plane always project into the same 2D frame.
        key = (round(n[0], 3), round(n[1], 3), round(n[2], 3), round(d, 3))
        drop_axis = max(range(3), key=lambda k: abs(key[k]))
        denom = abs(n[drop_axis])
        if denom <= 1e-6:
            continue
        ax_u, ax_v = (drop_axis + 1) % 3, (drop_axis + 2) % 3
        flat = [(p0[ax_u], p0[ax_v]), (p1[ax_u], p1[ax_v]), (p2[ax_u], p2[ax_v])]
        if _poly_area_2d(flat) < 0.0:
            flat.reverse()
        u0 = min(pt[0] for pt in flat)
        u1 = max(pt[0] for pt in flat)
        v0 = min(pt[1] for pt in flat)
        v1 = max(pt[1] for pt in flat)
        bounds = (u0, v0, u1, v1)
        sid = shell_ids[fi]

        for other_fi, other_flat, ob in buckets[key]:
            if shell_ids[other_fi] == sid:
                continue
            if min(u1, ob[2]) <= max(u0, ob[0]) + 1e-5:
                continue
            if min(v1, ob[3]) <= max(v0, ob[1]) + 1e-5:
                continue
            op0 = verts[faces[other_fi][0]]
            if abs(_dot(n, _sub(op0, p0))) > plane_tol:
                continue
            overlap_area = _clip_overlap_area_2d(flat, other_flat) / denom
            if overlap_area >= min_area:
                c = (
                    round((p0[0] + p1[0] + p2[0]) / 3.0, 4),
                    round((p0[1] + p1[1] + p2[1]) / 3.0, 4),
                    round((p0[2] + p1[2] + p2[2]) / 3.0, 4),
                )
                found.append((
                    overlap_area,
                    {
                        "area_m2": round(overlap_area, 6),
                        "face_a": other_fi,
                        "face_b": fi,
                        "shell_a": shell_ids[other_fi],
                        "shell_b": sid,
                        "centroid": list(c),
                    },
                ))
        buckets[key].append((fi, flat, bounds))

    found.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in found[:max_examples]]


def extract_glb_mesh(path: Path, *, weld_tol: float = 1e-4) -> tuple[list[Vec3], list[tuple[int, int, int]], list[int]]:
    """Extract world-space welded vertices, triangles, and primitive IDs from a GLB."""
    doc, binary = read_glb(path)
    verts: list[Vec3] = []
    weld_map: dict[tuple[int, int, int], int] = {}
    faces: list[tuple[int, int, int]] = []
    prim_ids: list[int] = []
    inv_tol = 1.0 / max(weld_tol, 1e-7)
    prim_counter = 0

    def add_vert(p: Vec3) -> int:
        key = (round(p[0] * inv_tol), round(p[1] * inv_tol), round(p[2] * inv_tol))
        existing = weld_map.get(key)
        if existing is not None:
            return existing
        idx = len(verts)
        verts.append(p)
        weld_map[key] = idx
        return idx

    for node, world in world_nodes(doc):
        if "mesh" not in node:
            continue
        mesh = doc["meshes"][uint(node["mesh"])]
        for primitive in mesh["primitives"]:
            mode = primitive.get("mode", 4)
            if mode != 4:
                continue
            pos_acc = doc["accessors"][uint(primitive["attributes"]["POSITION"])]
            if pos_acc.get("componentType") != 5126 or pos_acc.get("type") != "VEC3":
                raise ValueError("Expected float32 VEC3 POSITION accessor")
            p_off, p_stride = accessor_span(doc, binary, pos_acc, 3)
            p_count = uint(pos_acc["count"])
            local_to_global: list[int] = []
            for i in range(p_count):
                pt = struct.unpack_from("<3f", binary, p_off + i * p_stride)
                local_to_global.append(add_vert(_transform_point(world, pt)))

            if "indices" in primitive:
                idx_acc = doc["accessors"][uint(primitive["indices"])]
                fmt = INDEX_FORMATS[idx_acc["componentType"]]
                i_off, i_stride = accessor_span(doc, binary, idx_acc, 1)
                i_count = uint(idx_acc["count"])
                indices = [
                    struct.unpack_from(fmt, binary, i_off + i * i_stride)[0]
                    for i in range(i_count)
                ]
            else:
                indices = list(range(p_count))

            for k in range(0, len(indices) - 2, 3):
                a = local_to_global[indices[k]]
                b = local_to_global[indices[k + 1]]
                c = local_to_global[indices[k + 2]]
                if a == b or b == c or c == a:
                    continue
                faces.append((a, b, c))
                prim_ids.append(prim_counter)
            prim_counter += 1

    return verts, faces, prim_ids


def analyze_mesh(
    verts: list[Vec3],
    faces: list[tuple[int, int, int]],
    *,
    contact_tol: float = 0.002,
    coplanar_min_area: float = 1e-4,
    check_coplanar: bool = True,
) -> dict[str, Any]:
    """Audit shells, winding/volume, contact groups, detached parts, and Z-fighting."""
    n_verts = len(verts)
    if n_verts == 0 or not faces:
        raise ValueError("Empty mesh")

    parent = list(range(n_verts))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    directed_edges: collections.Counter[tuple[int, int]] = collections.Counter()
    for a, b, c in faces:
        directed_edges[(a, b)] += 1
        directed_edges[(b, c)] += 1
        directed_edges[(c, a)] += 1
        union(a, b)
        union(b, c)

    # Group faces and vertices by topological shell
    shell_faces: dict[int, list[int]] = collections.defaultdict(list)
    shell_verts: dict[int, set[int]] = collections.defaultdict(set)
    face_shell: list[int] = [0] * len(faces)
    for fi, (a, b, c) in enumerate(faces):
        root = find(a)
        face_shell[fi] = root
        shell_faces[root].append(fi)
        shell_verts[root].update((a, b, c))

    # Manifoldness & signed volume per closed shell
    nonmanifold_edges = 0
    boundary_edges = 0
    shell_open: dict[int, bool] = collections.defaultdict(bool)
    for (u, v), cnt in directed_edges.items():
        rev = directed_edges.get((v, u), 0)
        if cnt != 1 or rev != 1:
            shell_open[find(u)] = True
            if cnt == 1 and rev == 0:
                boundary_edges += 1
            else:
                nonmanifold_edges += 1

    inverted_shells: list[dict[str, Any]] = []
    shell_aabbs: dict[int, tuple[Vec3, Vec3]] = {}
    for sid, f_idxs in shell_faces.items():
        vs = [verts[i] for i in shell_verts[sid]]
        lo = (min(p[0] for p in vs), min(p[1] for p in vs), min(p[2] for p in vs))
        hi = (max(p[0] for p in vs), max(p[1] for p in vs), max(p[2] for p in vs))
        shell_aabbs[sid] = (lo, hi)
        if not shell_open[sid]:
            origin = verts[faces[f_idxs[0]][0]]
            vol = 0.0
            for fi in f_idxs:
                a, b, c = faces[fi]
                va = _sub(verts[a], origin)
                vb = _sub(verts[b], origin)
                vc = _sub(verts[c], origin)
                vol += _dot(va, _cross(vb, vc)) / 6.0
            if vol <= 0.0:
                inverted_shells.append({
                    "shell": sid,
                    "volume": round(vol, 6),
                    "triangles": len(f_idxs),
                    "centroid": [round(0.5 * (lo[i] + hi[i]), 4) for i in range(3)],
                    "span": [round(hi[i] - lo[i], 4) for i in range(3)],
                })

    # Contact groups via spatial hash on expanded shell AABBs
    shell_ids = list(shell_faces.keys())
    g_parent = {sid: sid for sid in shell_ids}

    def g_find(x: int) -> int:
        while g_parent[x] != x:
            g_parent[x] = g_parent[g_parent[x]]
            x = g_parent[x]
        return x

    def g_union(a: int, b: int) -> None:
        ra, rb = g_find(a), g_find(b)
        if ra != rb:
            g_parent[max(ra, rb)] = min(ra, rb)

    lo_all = (min(p[0] for p in verts), min(p[1] for p in verts), min(p[2] for p in verts))
    hi_all = (max(p[0] for p in verts), max(p[1] for p in verts), max(p[2] for p in verts))
    span_all = max(hi_all[i] - lo_all[i] for i in range(3))
    cell = max(span_all / 24.0, 0.25)

    def aabb_overlap(a: tuple[Vec3, Vec3], b: tuple[Vec3, Vec3], tol: float) -> bool:
        return (
            a[0][0] - tol <= b[1][0] and b[0][0] - tol <= a[1][0]
            and a[0][1] - tol <= b[1][1] and b[0][1] - tol <= a[1][1]
            and a[0][2] - tol <= b[1][2] and b[0][2] - tol <= a[1][2]
        )

    grid: dict[tuple[int, int, int], list[int]] = collections.defaultdict(list)
    for sid in shell_ids:
        lo, hi = shell_aabbs[sid]
        x0, x1 = math.floor((lo[0] - contact_tol) / cell), math.floor((hi[0] + contact_tol) / cell)
        y0, y1 = math.floor((lo[1] - contact_tol) / cell), math.floor((hi[1] + contact_tol) / cell)
        z0, z1 = math.floor((lo[2] - contact_tol) / cell), math.floor((hi[2] + contact_tol) / cell)
        # Cap giant shells to direct pairwise against existing cells
        if (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) > 512:
            for other in shell_ids:
                if other != sid and aabb_overlap(shell_aabbs[sid], shell_aabbs[other], contact_tol):
                    g_union(sid, other)
        else:
            for gx in range(x0, x1 + 1):
                for gy in range(y0, y1 + 1):
                    for gz in range(z0, z1 + 1):
                        bucket = grid[(gx, gy, gz)]
                        for other in bucket:
                            if aabb_overlap(shell_aabbs[sid], shell_aabbs[other], contact_tol):
                                g_union(sid, other)
                        bucket.append(sid)

    groups: dict[int, list[int]] = collections.defaultdict(list)
    for sid in shell_ids:
        groups[g_find(sid)].append(sid)
    ordered_groups = sorted(
        groups.values(),
        key=lambda sids: sum(len(shell_faces[s]) for s in sids),
        reverse=True,
    )

    detached_parts: list[dict[str, Any]] = []
    if len(ordered_groups) > 1:
        main_lo = (
            min(shell_aabbs[s][0][0] for s in ordered_groups[0]),
            min(shell_aabbs[s][0][1] for s in ordered_groups[0]),
            min(shell_aabbs[s][0][2] for s in ordered_groups[0]),
        )
        main_hi = (
            max(shell_aabbs[s][1][0] for s in ordered_groups[0]),
            max(shell_aabbs[s][1][1] for s in ordered_groups[0]),
            max(shell_aabbs[s][1][2] for s in ordered_groups[0]),
        )
        for grp in ordered_groups[1:]:
            glo = (
                min(shell_aabbs[s][0][0] for s in grp),
                min(shell_aabbs[s][0][1] for s in grp),
                min(shell_aabbs[s][0][2] for s in grp),
            )
            ghi = (
                max(shell_aabbs[s][1][0] for s in grp),
                max(shell_aabbs[s][1][1] for s in grp),
                max(shell_aabbs[s][1][2] for s in grp),
            )
            gap_vec = [
                max(0.0, glo[i] - main_hi[i], main_lo[i] - ghi[i]) for i in range(3)
            ]
            detached_parts.append({
                "shells": len(grp),
                "triangles": sum(len(shell_faces[s]) for s in grp),
                "aabb_gap_m": round(math.sqrt(sum(g * g for g in gap_vec)), 5),
                "centroid": [round(0.5 * (glo[i] + ghi[i]), 4) for i in range(3)],
                "span": [round(ghi[i] - glo[i], 4) for i in range(3)],
            })

    coplanar = (
        find_coplanar_overlaps(verts, faces, face_shell, min_area=coplanar_min_area)
        if check_coplanar
        else []
    )

    return {
        "triangles": len(faces),
        "welded_vertices": n_verts,
        "shells": len(shell_ids),
        "closed_shells": sum(1 for sid in shell_ids if not shell_open[sid]),
        "nonmanifold_edges": nonmanifold_edges,
        "boundary_edges": boundary_edges,
        "inverted_closed_shells": len(inverted_shells),
        "inverted_examples": inverted_shells[:10],
        "contact_groups": len(ordered_groups),
        "detached_parts": detached_parts[:20],
        "coplanar_pairs": len(coplanar),
        "coplanar_examples": coplanar,
        "bounds_min": [round(x, 5) for x in lo_all],
        "bounds_max": [round(x, 5) for x in hi_all],
        "size_m": [round(hi_all[i] - lo_all[i], 5) for i in range(3)],
    }


def run_self_test() -> dict[str, Any]:
    """Run 45-degree plane coplanar clipping control checks."""
    results = []
    for delta, expected in ((0.0, 0.45), (0.07, 0.24), (0.15, 0.0), (0.225, 0.0)):
        verts: list[Vec3] = []
        faces: list[tuple[int, int, int]] = []
        shells: list[int] = []
        for idx in range(2):
            skew = 1e-6 if idx else -1e-6
            v, _ = _norm((0.0, -1.0 + skew, 1.0 + skew))
            w = 0.15
            h = 3.0
            cx = idx * delta
            p0 = (cx - w * 0.5, -v[1] * h * 0.5, -v[2] * h * 0.5)
            p1 = (cx + w * 0.5, -v[1] * h * 0.5, -v[2] * h * 0.5)
            p2 = (cx + w * 0.5, v[1] * h * 0.5, v[2] * h * 0.5)
            p3 = (cx - w * 0.5, v[1] * h * 0.5, v[2] * h * 0.5)
            base = len(verts)
            verts.extend([p0, p1, p2, p3])
            faces.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])
            shells.extend([idx, idx])
        overlaps = find_coplanar_overlaps(verts, faces, shells, min_area=1e-6)
        actual = sum(item["area_m2"] for item in overlaps)
        if abs(actual - expected) >= 1e-4:
            raise AssertionError(f"delta={delta}: expected {expected}, got {actual}")
        results.append({"delta": delta, "expected": expected, "actual": round(actual, 6)})
    return {"self_test": "pass", "cases": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--glb", type=Path, help="LOD0 / primary GLB path")
    parser.add_argument("--lod1", type=Path, help="Optional LOD1 GLB path")
    parser.add_argument("--lod2", type=Path, help="Optional LOD2 GLB path")
    parser.add_argument("--max-contact-groups", type=int, default=1)
    parser.add_argument("--max-coplanar-pairs", type=int, default=0)
    parser.add_argument("--max-inverted-shells", type=int, default=0)
    parser.add_argument("--contact-tol", type=float, default=0.002)
    parser.add_argument("--coplanar-min-area", type=float, default=1e-4)
    parser.add_argument("--bounds-drift-tol", type=float, default=0.05)
    parser.add_argument("--skip-coplanar", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0
    if not args.glb:
        parser.error("--glb is required unless --self-test is passed")

    lods: list[tuple[str, Path]] = [("lod0", args.glb)]
    if args.lod1:
        lods.append(("lod1", args.lod1))
    if args.lod2:
        lods.append(("lod2", args.lod2))

    violations: list[str] = []
    report_lods: dict[str, Any] = {}
    ref_size: list[float] | None = None

    for label, path in lods:
        verts, faces, _ = extract_glb_mesh(path)
        stats = analyze_mesh(
            verts,
            faces,
            contact_tol=args.contact_tol,
            coplanar_min_area=args.coplanar_min_area,
            check_coplanar=not args.skip_coplanar,
        )
        stats["path"] = str(path)
        stats["bytes"] = path.stat().st_size
        stats["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        report_lods[label] = stats

        if stats["inverted_closed_shells"] > args.max_inverted_shells:
            violations.append(
                f"{label}: {stats['inverted_closed_shells']} inverted closed shells"
            )
        if stats["contact_groups"] > args.max_contact_groups:
            violations.append(
                f"{label}: {stats['contact_groups']} contact groups (max {args.max_contact_groups})"
            )
        if stats["coplanar_pairs"] > args.max_coplanar_pairs:
            violations.append(
                f"{label}: {stats['coplanar_pairs']} coplanar Z-fighting pairs (max {args.max_coplanar_pairs})"
            )
        if ref_size is None:
            ref_size = stats["size_m"]
        else:
            for ax, (a, b) in enumerate(zip(ref_size, stats["size_m"])):
                drift = abs(b - a) / max(a, 1e-4)
                if drift > args.bounds_drift_tol:
                    violations.append(
                        f"{label}: axis {ax} bounds drift {drift:.4f} > {args.bounds_drift_tol}"
                    )

    payload = {
        "pass": len(violations) == 0,
        "violations": violations,
        "lods": report_lods,
    }
    if args.out:
        write_json(args.out, payload)
    print(json.dumps(payload, indent=2))
    return 0 if payload["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
