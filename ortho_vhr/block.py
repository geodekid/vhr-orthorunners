import csv
import math
import os
from collections import Counter
from pathlib import Path

import numpy as np

from .ties import RpcScene


def control_observations(filename, scenes):
    paths = {os.path.normcase(os.path.abspath(scene.path)): index
             for index, scene in enumerate(scenes)}
    fields = {"scene_a", "pixel_a", "line_a", "scene_b", "pixel_b", "line_b"}
    with open(filename, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not fields.issubset(reader.fieldnames or []):
            raise ValueError("CSV tie point perlu scene_a, pixel_a, line_a, scene_b, pixel_b, line_b.")
        seen = set()
        for row in reader:
            try:
                ids = tuple(paths[os.path.normcase(os.path.abspath(row[f"scene_{side}"]))]
                            for side in ("a", "b"))
                pixels = tuple(tuple(float(row[f"{axis}_{side}"]) for axis in ("pixel", "line"))
                               for side in ("a", "b"))
                if ids[0] == ids[1]:
                    raise ValueError()
                for index, (x, y) in zip(ids, pixels):
                    raster = scenes[index].source
                    if not (-0.5 <= x < raster.RasterXSize - 0.5 and -0.5 <= y < raster.RasterYSize - 0.5):
                        raise ValueError()
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"Scene atau koordinat tie point tidak cocok pada baris {reader.line_num}.") from error
            key = tuple(sorted(zip(ids, pixels)))
            if key not in seen:
                seen.add(key)
                yield ids, pixels


def ground_derivative(scene, pixel):
    x, y = (value + 0.5 for value in pixel)
    ground = []
    for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
        ok, result = scene.transform.TransformPoint(False, x + dx, y + dy, 0)
        if not ok or not all(map(math.isfinite, result[:2])):
            raise ValueError(f"Tie point di luar cakupan RPC/DEM: {scene.path}")
        ground.append(np.asarray(result[:2]))
    origin, right, left, down, up = ground
    return origin, np.column_stack(((right - left) / 2, (down - up) / 2))


def solve_block(jobs, filename, active):
    """Fit per-image RPC translations, fixing controlled scenes or one anchor per component."""
    scenes = []
    for job in jobs:
        if not active():
            return None
        scenes.append(RpcScene(job, preview=False))
    graph = [set() for scene in scenes]
    observations = []
    for (a, b), (pixel_a, pixel_b) in control_observations(filename, scenes):
        if not active():
            return None
        ground_a, jac_a = ground_derivative(scenes[a], pixel_a)
        ground_b, jac_b = ground_derivative(scenes[b], pixel_b)
        if abs(ground_a[0] - ground_b[0]) > 180:
            raise ValueError("Penyesuaian blok belum mendukung pasangan yang melintasi antimeridian.")
        scale = np.diag([111320 * math.cos(math.radians((ground_a[1] + ground_b[1]) / 2)), 110574])
        observations.append((a, b, scale @ (ground_a - ground_b), scale @ jac_a, scale @ jac_b))
        graph[a].add(b)
        graph[b].add(a)
    if not observations:
        raise ValueError("CSV belum memuat tie point yang dapat digunakan.")
    fixed = set()
    unseen = set(range(len(scenes)))
    while unseen:
        start = min(unseen)
        component = {start}
        frontier = [start]
        while frontier:
            pending = graph[frontier.pop()] - component
            component.update(pending)
            frontier.extend(pending)
        unseen.difference_update(component)
        fixed.update([i for i in component if scenes[i].controlled] or [start])
    columns = {i: 2 * j for j, i in enumerate(i for i in range(len(scenes)) if i not in fixed)}
    rhs = np.asarray([row[2] for row in observations])
    matrix = np.zeros((len(observations), 2, 2 * len(columns)))
    for row, (a, b, _, jac_a, jac_b) in enumerate(observations):
        for index, term in ((a, jac_a), (b, -jac_b)):
            if index in columns:
                column = columns[index]
                matrix[row, :, column:column + 2] = term
    solution = np.zeros(2 * len(columns))
    if columns:
        weights = np.ones(len(observations))
        for _ in range(8):
            if not active():
                return None
            weighted = matrix * weights[:, None, None]
            solution, _, rank, _ = np.linalg.lstsq(
                weighted.reshape(-1, len(solution)), (rhs * weights[:, None]).ravel(), rcond=1e-10,
            )
            if rank != len(solution):
                raise ValueError("Jaringan tie point tidak cukup kuat untuk menentukan translasi RPC.")
            residual = np.linalg.norm(rhs - matrix @ solution, axis=1)
            cutoff = max(0.5, 2.5 * float(np.median(residual)))
            weights = np.sqrt(np.minimum(1, cutoff / np.maximum(residual, 1e-12)))
    before = float(np.sqrt(np.mean(np.sum(rhs ** 2, axis=1))))
    after = float(np.sqrt(np.mean(np.sum((rhs - matrix @ solution) ** 2, axis=1))))
    shifts = {scene.path: solution[columns[i]:columns[i] + 2].tolist() if i in columns else [0., 0.]
              for i, scene in enumerate(scenes)}
    anchors = ", ".join(Path(scenes[i].path).name for i in sorted(fixed))
    pairs = Counter(tuple(sorted(row[:2])) for row in observations)
    summary = (f"{len(observations)} tie point | RMSE horizontal relatif (aproksimasi): "
               f"{before:.2f} → {after:.2f} m\nReferensi tetap: {anchors}\n"
               f"{len(pairs)} pasangan terhubung | {sum(not neighbors for neighbors in graph)} scene tanpa tie point")
    return shifts, summary


def transfer_shift(reference_job, companion_job):
    """Map a reference displacement to companion pixels via their original RPCs."""
    reference = RpcScene(reference_job, preview=False)
    dx, dy = (a + b for a, b in zip(reference.control_shift, reference_job[10]))
    if not (dx or dy):
        return (0., 0.)
    companion = RpcScene(companion_job, preview=False)
    if companion.controlled:
        return (0., 0.)
    if reference.controlled:
        raw_job = (*reference_job[:8], "", *reference_job[9:])
        reference = RpcScene(raw_job, preview=False)
    samples = []
    for fy in (0.25, 0.5, 0.75):
        for fx in (0.25, 0.5, 0.75):
            x, y = reference.source.RasterXSize * fx, reference.source.RasterYSize * fy
            positions = []
            for px, py in ((x, y), (x + dx, y + dy)):
                ok, ground = reference.transform.TransformPoint(False, px, py, 0)
                if not ok:
                    break
                ok, point = companion.transform.TransformPoint(True, ground[0], ground[1], 0)
                if not ok or not (0 <= point[0] < companion.source.RasterXSize
                                  and 0 <= point[1] < companion.source.RasterYSize):
                    break
                positions.append(np.asarray(point[:2]))
            if len(positions) == 2:
                samples.append(positions[1] - positions[0])
    if len(samples) < 3:
        raise ValueError("Cakupan RPC/DEM tidak cukup untuk memindahkan koreksi PAN/MS. Ukur titik pada kedua komponen.")
    shift = np.median(samples, axis=0)
    if np.max(np.linalg.norm(samples - shift, axis=1)) > 1:
        raise ValueError("Koreksi PAN/MS berubah lebih dari satu piksel di area sampel. Ukur titik pada kedua komponen.")
    return tuple(map(float, shift))
