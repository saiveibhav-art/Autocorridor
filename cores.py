"""Step 1 of patch-to-patch mapping: find habitat cores (patches of tree cover) and show how
many there are at different minimum sizes, so YOU choose the threshold on purpose.

Run from a run folder (e.g. runs\\bannerghatta_test) after run.py has built output/work/landcover.tif:

    exec(open(r"C:\\autocorridor\\cores.py", encoding="utf-8").read())      # prints the size table
    main(min_ha=100)                                                       # also saves a core raster

Cores here = WorldCover class 10 (tree cover), 8-connected. The minimum area is a species-specific
choice that should come from a source (habitat requirements, protected-area boundaries), not from
what looks tidy on the map. No scipy needed.
"""
import json
import os

import numpy as np

CORE_CLASS = 10
THRESHOLDS_HA = (5, 10, 25, 50, 100, 250, 500, 1000)


def label_patches(mask):
    """8-connected component labelling. Returns (labels, n); label 0 = background."""
    rows, cols = mask.shape
    flat = mask.ravel().tolist()
    lab = [0] * (rows * cols)
    n = 0
    for start in np.flatnonzero(mask.ravel()).tolist():
        if lab[start]:
            continue
        n += 1
        lab[start] = n
        stack = [start]
        while stack:
            u = stack.pop()
            r, c = divmod(u, cols)
            for rr in (r - 1, r, r + 1):
                if rr < 0 or rr >= rows:
                    continue
                for cc in (c - 1, c, c + 1):
                    if cc < 0 or cc >= cols:
                        continue
                    v = rr * cols + cc
                    if flat[v] and not lab[v]:
                        lab[v] = n
                        stack.append(v)
    return np.array(lab, dtype=np.int32).reshape(rows, cols), n


def patch_stats(labels, n, cell_ha, gt):
    """Area (ha) and centroid (x, y in the raster's CRS) of every patch, index 0 = label 1."""
    counts = np.bincount(labels.ravel(), minlength=n + 1)[1:]
    rr, cc = np.indices(labels.shape)
    sr = np.bincount(labels.ravel(), weights=rr.ravel(), minlength=n + 1)[1:]
    sc = np.bincount(labels.ravel(), weights=cc.ravel(), minlength=n + 1)[1:]
    row_c = sr / np.maximum(counts, 1)
    col_c = sc / np.maximum(counts, 1)
    x = gt[0] + (col_c + 0.5) * gt[1]
    y = gt[3] + (row_c + 0.5) * gt[5]
    return counts * cell_ha, x, y


def size_table(areas_ha, thresholds=THRESHOLDS_HA):
    rows = []
    for t in thresholds:
        sel = areas_ha >= t
        rows.append((t, int(sel.sum()), float(areas_ha[sel].sum())))
    return rows


def main(min_ha=None, config_path="config.json"):
    from osgeo import gdal
    cfg = json.load(open(config_path, encoding="utf-8"))
    path = os.path.join(cfg["workdir"], "landcover.tif")
    ds = gdal.Open(path)
    gt = ds.GetGeoTransform()
    lc = ds.GetRasterBand(1).ReadAsArray()
    cell_ha = abs(gt[1] * gt[5]) / 10000.0
    labels, n = label_patches(lc == CORE_CLASS)
    areas, x, y = patch_stats(labels, n, cell_ha, gt)
    total = float((lc == CORE_CLASS).sum() * cell_ha)
    print("Tree-cover patches (class %d, 8-connected): %d patches, %.0f ha in total" % (CORE_CLASS, n, total))
    print("\n  min area (ha)   patches   total area (ha)   share of tree cover")
    for t, k, a in size_table(areas):
        print("  %13d   %7d   %15.0f   %17.0f%%" % (t, k, a, 100 * a / total if total else 0))
    print("\nLargest patches (area ha, centre x, y in %s):" % cfg.get("target_crs", "raster CRS"))
    for i in np.argsort(areas)[::-1][:8]:
        print("  %8.0f   %.0f, %.0f" % (areas[i], x[i], y[i]))
    if min_ha is None:
        print("\nPick a minimum area from a source (not by eye), then run:  main(min_ha=<value>)")
        return labels, areas
    keep = np.flatnonzero(areas >= min_ha) + 1
    remap = np.zeros(n + 1, dtype=np.int32)
    remap[keep] = np.arange(1, len(keep) + 1)
    cores = remap[labels]
    out = os.path.join(cfg["workdir"].replace("work", ""), "cores_min%dha.tif" % min_ha)
    t = gdal.GetDriverByName("GTiff").Create(out, ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Int16)
    t.SetGeoTransform(gt)
    t.SetProjection(ds.GetProjection())
    b = t.GetRasterBand(1)
    b.WriteArray(cores.astype("int16"))
    b.SetNoDataValue(0)
    t.FlushCache()
    b = None
    t = None
    print("\n%d cores of at least %d ha saved to %s" % (len(keep), min_ha, out))
    return cores, areas[keep - 1]


if __name__ == "__main__" or "iface" in globals():
    main()
