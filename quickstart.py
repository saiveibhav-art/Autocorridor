"""quickstart: location in, corridor layers out (one call, inside the QGIS Python console).

    exec(open(r"C:\\path\\to\\Autocorridor\\quickstart.py", encoding="utf-8").read())
    CODE = r"C:\\path\\to\\Autocorridor"                 # the folder that holds autobox.py, linkages.py, config.json
    quickstart("my_site", 12.80, 77.60, base_dir=CODE)              # 1) data + friction, PRINTS the core-size table
    quickstart("my_site", 12.80, 77.60, base_dir=CODE, min_ha=100)  # 2) links between cores, layers added to QGIS

min_ha (the smallest habitat patch that counts as a core) is YOUR choice and needs a source: the first
call only prints the table so you can choose on purpose. Data already downloaded is reused, and the slow
friction build is skipped when output/friction.tif exists (rebuild=True forces it).

SCREENING SCENARIO ONLY. Not validated against movement data. The resistance values come from one elephant
study in southern India plus the author's choices, so locations outside India are refused unless you
set allow_outside_calibration=True and supply your own cited values. Do not use for planning decisions.
"""
import csv
import glob
import json
import os
import sys

BANNER = ("AutoCorridor screening run: NOT validated. Resistance values come from one elephant study in "
          "southern India plus the author's choices. Do not use for planning decisions.")


# ---------------------------------------------------------------- helpers (testable without QGIS)
def newest(run_dir, pattern):
    files = glob.glob(os.path.join(run_dir, "output", pattern))
    return max(files, key=os.path.getmtime) if files else None


def collect_outputs(run_dir):
    """Latest file for each result (a locked file makes the tool write *_v2, *_v3 ...)."""
    return {"friction": newest(run_dir, "friction.tif"),
            "cores": newest(run_dir, "linkage_cores*.tif"),
            "corridor_count": newest(run_dir, "linkage_corridor_count*.tif"),
            "paths": newest(run_dir, "linkage_paths*.gpkg"),
            "csv": newest(run_dir, "linkages*.csv")}


def remove_project_layers(project, run_dir):
    """Take this run's layers out of the QGIS project first, so Windows does not lock the files."""
    base = os.path.abspath(run_dir).lower()
    removed = []
    for lid, lyr in list(project.mapLayers().items()):
        src = os.path.abspath(lyr.source().split("|")[0]).lower()
        if src.startswith(base):
            project.removeMapLayer(lid)
            removed.append(lyr.name())
    return removed


def add_layers(project, outputs, make_raster, make_vector):
    added = []
    for key, name, maker in (("friction", "friction", make_raster), ("cores", "cores", make_raster),
                             ("corridor_count", "corridor count", make_raster), ("paths", "link paths", make_vector)):
        path = outputs.get(key)
        if not path:
            continue
        lyr = maker(path, name)
        if lyr is not None and lyr.isValid():
            project.addMapLayer(lyr)
            added.append(name)
        else:
            print("could not load %s (%s)" % (name, path))
    return added


def weakest_links(csv_path, n=5):
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    rows.sort(key=lambda r: float(r["lcp_cost"]), reverse=True)
    return len(rows), rows[:n]


def find_code_dir(base_dir=None):
    """Folder that holds autobox.py, linkages.py and config.json (the downloaded repository)."""
    need = ("autobox.py", "linkages.py", "config.json")
    if base_dir:                                   # an explicit folder must be right; never fall back silently
        if all(os.path.isfile(os.path.join(base_dir, f)) for f in need):
            return os.path.abspath(base_dir)
        raise FileNotFoundError("base_dir=%r does not contain autobox.py, linkages.py and config.json" % base_dir)
    cands = []
    if "__file__" in globals():
        cands.append(os.path.dirname(os.path.abspath(__file__)))
    cands += [os.getcwd()] + list(sys.path)
    for c in cands:
        if c and all(os.path.isfile(os.path.join(c, f)) for f in need):
            return os.path.abspath(c)
    raise FileNotFoundError(
        "Cannot find the AutoCorridor code folder (the one containing autobox.py, linkages.py and config.json). "
        "Pass it explicitly, e.g. quickstart('my_site', 12.8, 77.6, base_dir=r'C:\\path\\to\\Autocorridor')")


# ---------------------------------------------------------------- the one call
def quickstart(name, lat, lon, size_km=20, min_ha=None, tol_pct=5.0, merge_gap_m=0, base_dir=None,
               rebuild=False, add_to_project=True, allow_outside_calibration=False):
    base_dir = find_code_dir(base_dir)
    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)
    for m in ("autobox", "harmonize", "friction", "corridor", "cores", "linkages"):
        sys.modules.pop(m, None)                 # never run a stale copy cached in the console
    import autobox

    print(BANNER + "\n")
    start_dir = os.getcwd()
    run_dir = autobox.prepare_run(name, lat, lon, size_km, base_dir=base_dir,
                                  allow_outside_calibration=allow_outside_calibration)
    project = None
    if add_to_project:
        try:
            from qgis.core import QgsProject
            project = QgsProject.instance()
            gone = remove_project_layers(project, run_dir)
            if gone:
                print("removed old layers from the project (so files are not locked): %s" % ", ".join(gone))
        except ImportError:
            print("not running inside QGIS: results are written to disk only")
    try:
        os.chdir(run_dir)
        if rebuild or not os.path.exists(os.path.join("output", "friction.tif")):
            print("\nbuilding the friction surface (a few minutes) ...")
            from harmonize import harmonize
            from friction import build_friction
            cfg = json.load(open("config.json", encoding="utf-8"))
            print("written:", build_friction(harmonize(cfg), cfg))
        else:
            print("\nfriction surface already exists, skipping the rebuild (rebuild=True forces it)")
        import cores
        if min_ha is None:
            print("\nHabitat cores = tree-cover patches. Choose the minimum size from a source, then call again with min_ha=<value>.\n")
            cores.main()
            return {"run_dir": run_dir}
        import linkages
        print("\nfinding links between cores of at least %s ha ..." % min_ha)
        linkages.main(min_ha=min_ha, tol_pct=tol_pct, merge_gap_m=merge_gap_m)
        outputs = collect_outputs(run_dir)
        if outputs["csv"]:
            n, worst = weakest_links(outputs["csv"])
            print("\n%d links. Highest-cost (weakest) links, cost in friction units x cells, comparable only within this run:" % n)
            for r in worst:
                print("  cores %s-%s  cost %s  length %s km  (%s ha and %s ha)" % (
                    r["core_a"], r["core_b"], r["lcp_cost"], r["length_km"], r["area_a_ha"], r["area_b_ha"]))
        if project is not None:
            from qgis.core import QgsRasterLayer, QgsVectorLayer
            added = add_layers(project, outputs,
                               lambda p, nm: QgsRasterLayer(p, nm), lambda p, nm: QgsVectorLayer(p, nm, "ogr"))
            print("\nadded to the project: %s" % ", ".join(added))
        print("\nfiles are in %s\\output\n%s" % (run_dir, BANNER))
        outputs["run_dir"] = run_dir
        return outputs
    finally:
        os.chdir(start_dir)
