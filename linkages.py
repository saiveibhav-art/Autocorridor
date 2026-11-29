"""Step 2 of patch-to-patch mapping: link neighbouring habitat cores.

For every pair of cores that are neighbours (their cost-distance regions touch) it finds the
least-cost path and a corridor swath, and writes a table, a path layer and a corridor-count raster.

Run from a run folder (e.g. runs\\bannerghatta_test) after run.py has built output/friction.tif:

    exec(open(r"C:\\autocorridor\\linkages.py", encoding="utf-8").read())
    main(min_ha=100)          # cores = tree-cover patches of at least 100 ha (YOUR choice, with a source)
    main(min_ha=25, merge_gap_m=90)   # optional: also merge cores separated by gaps of <= 90 m (YOUR choice)
Links whose path runs through a third core are dropped by default (drop_pass_through=False keeps them).

Cores = WorldCover class 10 patches (see cores.py). Pure NumPy + heapq; no extra packages.
This is a screening scenario. Nothing here is validated against movement data.
"""
import csv
import heapq
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.getcwd())
for _m in ("corridor", "cores"):
    sys.modules.pop(_m, None)          # avoid a stale copy cached in the console
from corridor import prepare_cost, NODATA
from cores import label_patches, CORE_CLASS

_SQ2 = math.sqrt(2.0)
_NB = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
       (-1, -1, _SQ2), (-1, 1, _SQ2), (1, -1, _SQ2), (1, 1, _SQ2)]


# ------------------------------------------------------------ core algorithms (no GIS needed)
def _dijkstra(cost, labels, stop_mask=None, track=False):
    """Multi-source Dijkstra. Every cell with labels > 0 starts at cost 0 and passes its label on.
    Moving between cells costs mean(friction) x step length. Optionally stops at the first cell of
    stop_mask. Returns (dist, owner, prev, hit)."""
    rows, cols = cost.shape
    flat = cost.ravel().tolist()
    lab = labels.ravel().tolist()
    stop = stop_mask.ravel().tolist() if stop_mask is not None else None
    N = rows * cols
    dist = [math.inf] * N
    owner = [0] * N
    prev = [-1] * N if track else None
    heap = []
    for i in np.flatnonzero(labels.ravel()).tolist():
        dist[i] = 0.0
        owner[i] = lab[i]
        heap.append((0.0, i))
    heapq.heapify(heap)
    pop, push = heapq.heappop, heapq.heappush
    hit = -1
    while heap:
        d, u = pop(heap)
        if d > dist[u]:
            continue
        if stop is not None and stop[u]:
            hit = u
            break
        r, c = divmod(u, cols)
        cu = flat[u]
        for dr, dc, w in _NB:
            rr, cc = r + dr, c + dc
            if rr < 0 or rr >= rows or cc < 0 or cc >= cols:
                continue
            v = rr * cols + cc
            cv = flat[v]
            if cv == math.inf:
                continue
            nd = d + 0.5 * (cu + cv) * w
            if nd < dist[v]:
                dist[v] = nd
                owner[v] = owner[u]
                if track:
                    prev[v] = u
                push(heap, (nd, v))
    return (np.array(dist).reshape(rows, cols), np.array(owner, dtype=np.int32).reshape(rows, cols),
            prev, hit)


def neighbour_pairs(cost, dist, owner):
    """Pairs of cores whose regions touch -> {(a, b): approximate link cost across the boundary}."""
    R, C = owner.shape
    best = {}
    for dr, dc, w in ((0, 1, 1.0), (1, 0, 1.0), (1, 1, _SQ2), (1, -1, _SQ2)):
        r0, r1 = 0, R - dr
        c0, c1 = (0, C - dc) if dc >= 0 else (-dc, C)
        A, B = owner[r0:r1, c0:c1], owner[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        dA, dB = dist[r0:r1, c0:c1], dist[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        cA, cB = cost[r0:r1, c0:c1], cost[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
        m = (A > 0) & (B > 0) & (A != B) & np.isfinite(dA) & np.isfinite(dB)
        if not m.any():
            continue
        link = dA[m] + dB[m] + 0.5 * (cA[m] + cB[m]) * w
        lo, hi = np.minimum(A[m], B[m]), np.maximum(A[m], B[m])
        for x, y, l in zip(lo.tolist(), hi.tolist(), link.tolist()):
            if l < best.get((x, y), math.inf):
                best[(x, y)] = l
    return best


def merge_close_cores(labels, res_m, merge_gap_m):
    """Merge cores whose gap is <= merge_gap_m (a modelling choice: give it a source).
    Each core is grown by half the gap; touching cores become one. Only original core cells keep a label."""
    if merge_gap_m <= 0:
        return labels
    r = int(math.ceil(merge_gap_m / (2.0 * res_m)))
    mask = labels > 0
    H, W = mask.shape
    pad = np.pad(mask, r)
    grown = np.zeros_like(mask)
    for dr in range(-r, r + 1):
        for dc in range(-r, r + 1):
            if dr * dr + dc * dc <= r * r:
                grown |= pad[r + dr: r + dr + H, r + dc: r + dc + W]
    comp, _ = label_patches(grown)
    out = np.where(mask, comp, 0).astype(np.int32)
    ids = np.unique(out[out > 0])
    remap = np.zeros(int(out.max()) + 1, dtype=np.int32)
    remap[ids] = np.arange(1, len(ids) + 1)
    return remap[out]


def link_path(cost, labels, a, b):
    """Least-cost path from any cell of core a to any cell of core b -> (list of (row, col), cost)."""
    _, _, prev, hit = _dijkstra(cost, np.where(labels == a, a, 0), stop_mask=(labels == b), track=True)
    if hit < 0:
        return [], math.inf
    cols = cost.shape[1]
    path, u = [], hit
    while u != -1:
        path.append(divmod(u, cols))
        u = prev[u]
    return path[::-1], None


def compute_linkages(cost, labels, res_m, tol_pct=5.0, drop_pass_through=True, log=print):
    ids = [int(i) for i in np.unique(labels) if i > 0]
    dist, owner, _, _ = _dijkstra(cost, labels)
    pairs = neighbour_pairs(cost, dist, owner)
    cd = {}

    def cdist(k):
        if k not in cd:
            cd[k] = _dijkstra(cost, np.where(labels == k, k, 0))[0]
        return cd[k]

    results, count = [], np.zeros(cost.shape, dtype=np.int16)
    for n, ((a, b), _) in enumerate(sorted(pairs.items(), key=lambda kv: kv[1]), 1):
        tot = cdist(a) + cdist(b)
        fin = np.isfinite(tot)
        if not fin.any():
            continue
        best = float(tot[fin].min())
        mask = tot <= best * (1 + tol_pct / 100.0)
        path, _ = link_path(cost, labels, a, b)
        crossed = sorted({int(labels[p]) for p in path} - {0, a, b})
        if crossed and drop_pass_through:
            log("  link %d/%d: cores %d-%d dropped (path passes through core %s; it is covered by shorter links)"
                % (n, len(pairs), a, b, ", ".join(map(str, crossed))))
            continue
        length = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(path, path[1:])) * res_m
        results.append({"a": a, "b": b, "cost": best, "path": path, "length_m": length, "through": crossed,
                        "corridor_km2": float(mask.sum()) * res_m * res_m / 1e6})
        count += mask
        log("  link %d/%d: cores %d-%d  cost %.0f  length %.1f km" % (n, len(pairs), a, b, best, length / 1000))
    return results, count, ids


def _free_path(path):
    """Return path if it can be (over)written. If the file exists and is locked (e.g. loaded in QGIS on
    Windows), return the first free name path_v2, path_v3, ... instead."""
    if not os.path.exists(path):
        return path
    try:
        os.rename(path, path + ".chk")
        os.rename(path + ".chk", path)
        return path
    except OSError:
        stem, ext = os.path.splitext(path)
        k = 2
        while os.path.exists("%s_v%d%s" % (stem, k, ext)):
            k += 1
        alt = "%s_v%d%s" % (stem, k, ext)
        print("NOTE: %s is locked (probably loaded in QGIS); writing %s instead" % (path, alt))
        return alt


# ------------------------------------------------------------ files (needs GDAL/OGR from QGIS)
def main(min_ha=None, tol_pct=5.0, merge_gap_m=0, drop_pass_through=True, config_path="config.json"):
    if min_ha is None:
        raise ValueError("Choose min_ha yourself (with a source), e.g. main(min_ha=100). See cores.py.")
    from osgeo import gdal, ogr, osr
    cfg = json.load(open(config_path, encoding="utf-8"))
    os.makedirs("output", exist_ok=True)
    out_csv = _free_path("output/linkages.csv")
    out_count = _free_path("output/linkage_corridor_count.tif")
    out_cores = _free_path("output/linkage_cores.tif")
    out_gpkg = _free_path("output/linkage_paths.gpkg")
    fds = gdal.Open(cfg["output_friction"])
    gt, proj = fds.GetGeoTransform(), fds.GetProjection()
    fb = fds.GetRasterBand(1)
    friction = fb.ReadAsArray()
    nd = fb.GetNoDataValue()
    lc = gdal.Open(os.path.join(cfg["workdir"], "landcover.tif")).ReadAsArray()
    if lc.shape != friction.shape:
        raise ValueError("land cover and friction grids differ: %s vs %s" % (lc.shape, friction.shape))
    res = abs(gt[1])
    cell_ha = res * res / 10000.0
    cost = prepare_cost(friction, NODATA if nd is None else nd)
    labels, n = label_patches(lc == CORE_CLASS)
    areas = np.bincount(labels.ravel(), minlength=n + 1)[1:] * cell_ha
    keep = np.flatnonzero(areas >= min_ha) + 1
    remap = np.zeros(n + 1, dtype=np.int32)
    remap[keep] = np.arange(1, len(keep) + 1)
    cores = remap[labels]
    if merge_gap_m > 0:
        before = int(cores.max())
        cores = merge_close_cores(cores, res, merge_gap_m)
        print("merged cores separated by gaps <= %d m: %d -> %d cores (the gap is a modelling choice; cite a source)"
              % (merge_gap_m, before, int(cores.max())))
        keep = np.arange(1, int(cores.max()) + 1)
    core_ha = {int(k): float(c) for k, c in enumerate(np.bincount(cores.ravel(), minlength=int(cores.max()) + 1) * cell_ha) if k > 0}
    print("%d cores of at least %d ha (of %d tree-cover patches)" % (len(core_ha), min_ha, n))
    if len(core_ha) < 2:
        print("Need at least 2 cores. Lower min_ha, or use a box with more habitat.")
        return None
    results, count, ids = compute_linkages(cost, cores, res, tol_pct, drop_pass_through)
    with open(out_csv, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["core_a", "core_b", "area_a_ha", "area_b_ha", "lcp_cost", "length_km", "corridor_km2"])
        for r in results:
            w.writerow([r["a"], r["b"], round(core_ha[r["a"]]), round(core_ha[r["b"]]), round(r["cost"]),
                        round(r["length_m"] / 1000, 2), round(r["corridor_km2"], 1)])
    t = gdal.GetDriverByName("GTiff").Create(out_count, fds.RasterXSize,
                                             fds.RasterYSize, 1, gdal.GDT_Byte)
    t.SetGeoTransform(gt)
    t.SetProjection(proj)
    b = t.GetRasterBand(1)
    b.WriteArray(np.minimum(count, 255).astype("uint8"))
    b.SetNoDataValue(0)
    t.FlushCache()
    b = None
    t = None
    t = gdal.GetDriverByName("GTiff").Create(out_cores, fds.RasterXSize, fds.RasterYSize,
                                             1, gdal.GDT_Int16)
    t.SetGeoTransform(gt)
    t.SetProjection(proj)
    b = t.GetRasterBand(1)
    b.WriteArray(cores.astype("int16"))
    b.SetNoDataValue(0)
    t.FlushCache()
    b = None
    t = None
    drv = ogr.GetDriverByName("GPKG")
    if os.path.exists(out_gpkg):
        drv.DeleteDataSource(out_gpkg)
    ds = drv.CreateDataSource(out_gpkg)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(proj)
    lyr = ds.CreateLayer("linkages", srs, ogr.wkbLineString)
    for name, typ in (("core_a", ogr.OFTInteger), ("core_b", ogr.OFTInteger), ("cost", ogr.OFTReal),
                      ("length_km", ogr.OFTReal), ("corr_km2", ogr.OFTReal)):
        lyr.CreateField(ogr.FieldDefn(name, typ))
    for r in results:
        line = ogr.Geometry(ogr.wkbLineString)
        for rr, cc in r["path"]:
            line.AddPoint_2D(gt[0] + (cc + 0.5) * gt[1], gt[3] + (rr + 0.5) * gt[5])
        feat = ogr.Feature(lyr.GetLayerDefn())
        for k, v in (("core_a", r["a"]), ("core_b", r["b"]), ("cost", r["cost"]),
                     ("length_km", r["length_m"] / 1000), ("corr_km2", r["corridor_km2"])):
            feat.SetField(k, v)
        feat.SetGeometry(line)
        lyr.CreateFeature(feat)
    ds = None
    print("\nSaved: %s, %s, %s, %s" % (out_csv, out_gpkg, out_count, out_cores))
    print("Corridors are %.0f%% tolerance swaths; overlapping swaths are counted in linkage_corridor_count.tif" % tol_pct)
    return results


if __name__ == "__main__" and "iface" in globals():
    pass
