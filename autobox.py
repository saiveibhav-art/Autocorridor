"""AutoBox: turn a location (latitude, longitude) into a ready-to-run AutoCorridor folder.

    run_dir = prepare_run("my_site", 12.80, 77.60, size_km=20)

What it does
  1. Draws a square box around the point and picks the UTM zone.
  2. Fetches elevation, land cover, canopy (all clipped from public cloud files) and
     OpenStreetMap roads, and derives the settlements layer from the land-cover built-up class.
  3. Writes runs/<name>/ with data/, config.json, lookup_landcover.csv and SOURCES.txt.
Then run the existing pipeline (harmonize + friction) from that folder.

Honest limits
  * The resistance values come from ONE elephant study in southern India (plus my own choices).
    By default the tool REFUSES locations outside a rough India bounding box.
  * The network steps (GDAL remote reads and the Overpass request) have not been tested on
    your install. If one fails, drop your own file into runs/<name>/data/ and run again; any
    layer that already exists is used as is.
  * Output is a screening scenario, not a boundary. No validation has been done.
"""
import datetime
import json
import math
import os
import re
import shutil
import urllib.parse

# crude bounding box of India (lat_min, lat_max, lon_min, lon_max); NOT a species range
CALIBRATION_REGION = (6.5, 36.0, 68.0, 97.5)
MAX_SIZE_KM = 40
# public Overpass servers, tried in order (the lz4/z hosts are official alternates; kumi.systems is a community mirror).
# Not all have been verified from your install. Please keep usage light: one query per run.
OVERPASS_URLS = ["https://overpass-api.de/api/interpreter",
                 "https://lz4.overpass-api.de/api/interpreter",
                 "https://z.overpass-api.de/api/interpreter",
                 "https://overpass.kumi.systems/api/interpreter"]
WORLDCOVER_BASE = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
HANSEN_BASE = "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2024-v1.12/"
COPDEM_BASE = "https://copernicus-dem-30m.s3.amazonaws.com/"
ROAD_REGEX = "^(motorway|trunk|primary|secondary|tertiary)(_link)?$"


# ---------------------------------------------------------------- pure helpers (no GIS needed)
def slugify(name):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", name.strip()).strip("_")
    if not s:
        raise ValueError("Give the site a name, e.g. 'bannerghatta_north'")
    return s


def utm_epsg(lat, lon):
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    return (32600 if lat >= 0 else 32700) + zone


def box_from_point(lat, lon, size_km):
    """Return ((west, south, east, north) in degrees, UTM EPSG code). Spherical approximation."""
    if not (-80 <= lat <= 80) or not (-180 <= lon <= 180):
        raise ValueError("Latitude must be within +-80 and longitude within +-180 (degrees)")
    half = size_km / 2.0
    dlat = half / 110.574
    dlon = half / (111.320 * math.cos(math.radians(lat)))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat), utm_epsg(lat, lon)


def _grid_cells(lo, hi, step):
    first = math.floor(lo / step)
    last = math.floor((hi - 1e-9) / step)
    return [i * step for i in range(first, last + 1)]


def _ns(v):
    return "N" if v >= 0 else "S"


def _ew(v):
    return "E" if v >= 0 else "W"


def worldcover_urls(bbox):
    w, s, e, n = bbox
    urls = []
    for lat0 in _grid_cells(s, n, 3):
        for lon0 in _grid_cells(w, e, 3):
            tile = "%s%02d%s%03d" % (_ns(lat0), abs(lat0), _ew(lon0), abs(lon0))   # SW corner
            urls.append(WORLDCOVER_BASE + "ESA_WorldCover_10m_2021_v200_%s_Map.tif" % tile)
    return urls


def hansen_urls(bbox):
    w, s, e, n = bbox
    urls = []
    for lat0 in _grid_cells(s, n, 10):
        top = lat0 + 10                                   # tiles are named by their NW corner
        for lon0 in _grid_cells(w, e, 10):
            tile = "%02d%s_%03d%s" % (abs(top), _ns(top), abs(lon0), _ew(lon0))
            urls.append(HANSEN_BASE + "Hansen_GFC-2024-v1.12_treecover2000_%s.tif" % tile)
    return urls


def copdem_urls(bbox):
    # NAMING PATTERN NOT VERIFIED against the bucket listing; failures are reported clearly.
    w, s, e, n = bbox
    urls = []
    for lat0 in _grid_cells(s, n, 1):
        for lon0 in _grid_cells(w, e, 1):
            name = "Copernicus_DSM_COG_10_%s%02d_00_%s%03d_00_DEM" % (_ns(lat0), abs(lat0), _ew(lon0), abs(lon0))
            urls.append(COPDEM_BASE + "%s/%s.tif" % (name, name))
    return urls


def overpass_query(bbox):
    w, s, e, n = bbox
    return ('[out:json][timeout:90];way["highway"~"%s"](%.5f,%.5f,%.5f,%.5f);out geom;'
            % (ROAD_REGEX, s, w, n, e))


def overpass_to_geojson(text):
    """Overpass JSON ('out geom') -> GeoJSON FeatureCollection of LineStrings (WGS84)."""
    data = json.loads(text)
    feats = []
    for el in data.get("elements", []):
        if el.get("type") != "way" or len(el.get("geometry", [])) < 2:
            continue
        tags = el.get("tags", {})
        feats.append({"type": "Feature", "id": el["id"],
                      "properties": {"osm_id": el["id"], "highway": tags.get("highway"),
                                     "bridge": tags.get("bridge"), "tunnel": tags.get("tunnel")},
                      "geometry": {"type": "LineString",
                                   "coordinates": [[p["lon"], p["lat"]] for p in el["geometry"]]}})
    return {"type": "FeatureCollection", "features": feats}


def check_location(lat, lon, size_km, allow_outside_calibration=False):
    if not (0 < size_km <= MAX_SIZE_KM):
        raise ValueError("size_km must be between 0 and %d (the pure-Python solver gets slow beyond that)" % MAX_SIZE_KM)
    la0, la1, lo0, lo1 = CALIBRATION_REGION
    if not (la0 <= lat <= la1 and lo0 <= lon <= lo1) and not allow_outside_calibration:
        raise ValueError(
            "This location is outside the rough India bounding box. The resistance values were taken "
            "from an elephant study in southern India and do not transfer elsewhere. "
            "Set allow_outside_calibration=True only if you will supply your own, cited values.")


# ---------------------------------------------------------------- network / GIS steps (QGIS only)
def fetch_remote_raster(urls, dst, bbox):
    """Clip a window out of one or more cloud-hosted GeoTIFFs with GDAL (/vsicurl/)."""
    from osgeo import gdal
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
    gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        ok, missing = [], []
        for u in urls:
            ds = gdal.Open("/vsicurl/" + u)
            (ok if ds is not None else missing).append(u)
            ds = None
    finally:
        gdal.PopErrorHandler()
    if not ok:
        raise RuntimeError("Could not open any remote tile. Tried:\n  " + "\n  ".join(urls) +
                           "\nCheck your connection, or put your own file at " + dst)
    vrt = gdal.BuildVRT("/vsimem/_autobox.vrt", ["/vsicurl/" + u for u in ok])
    w, s, e, n = bbox
    out = gdal.Translate(dst, vrt, projWin=[w, n, e, s])
    out = None
    vrt = None
    return {"tiles_used": ok, "tiles_missing": missing}


def _http_get_text(url):
    from qgis.core import QgsBlockingNetworkRequest
    from qgis.PyQt.QtCore import QUrl
    from qgis.PyQt.QtNetwork import QNetworkRequest
    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", b"AutoCorridor/0.1 (research; github.com/saiveibhav-art/Autocorridor)")
    blocker = QgsBlockingNetworkRequest()
    if blocker.get(req) != QgsBlockingNetworkRequest.NoError:
        raise RuntimeError("Overpass request failed: %s" % blocker.errorMessage())
    return bytes(blocker.reply().content()).decode("utf-8")


def fetch_roads(bbox, dst, endpoints=None, attempts=2, wait_s=8):
    """Ask Overpass for major roads; retry and fall back to other servers on errors such as 502."""
    import time
    q = urllib.parse.quote(overpass_query(bbox))
    errors, text, used = [], None, None
    for url in (endpoints or OVERPASS_URLS):
        for k in range(attempts):
            try:
                body = _http_get_text(url + "?data=" + q)
                data = json.loads(body)                       # rejects HTML error pages
                if data.get("remark") and not data.get("elements"):
                    raise RuntimeError("server remark: %s" % data["remark"][:100])
                text, used = body, url
                break
            except Exception as ex:
                errors.append("%s -> %s" % (url, str(ex)[:140]))
                if k + 1 < attempts:
                    time.sleep(wait_s)
        if text is not None:
            break
    if text is None:
        raise RuntimeError("All Overpass servers failed:\n  " + "\n  ".join(errors) +
                           "\nTry again in a few minutes, or put your own roads file at " + dst)
    gj = overpass_to_geojson(text)
    if not gj["features"]:
        raise RuntimeError("No major roads (motorway..tertiary) found in this box. The pipeline "
                           "currently needs at least some; supply data/roads.geojson yourself.")
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(gj, f)
    return len(gj["features"]), used


def make_settlements(landcover_tif, dst_gpkg, work_tif, built_class=50):
    """Polygonize the WorldCover built-up class (same logic that worked in make_settlements.py)."""
    import processing
    from osgeo import gdal
    ds = gdal.Open(landcover_tif)
    built = (ds.GetRasterBand(1).ReadAsArray() == built_class).astype("uint8")
    if built.sum() == 0:
        raise RuntimeError("No built-up cells in this box, so no settlements layer can be made. "
                           "The pipeline currently needs at least some.")
    o = gdal.GetDriverByName("GTiff").Create(work_tif, ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Byte)
    o.SetGeoTransform(ds.GetGeoTransform())
    o.SetProjection(ds.GetProjection())
    b = o.GetRasterBand(1)
    b.WriteArray(built)
    b.SetNoDataValue(0)
    o.FlushCache()
    b = None
    o = None
    ds = None
    processing.run("gdal:polygonize", {"INPUT": work_tif, "BAND": 1, "FIELD": "DN",
                                       "EIGHT_CONNECTEDNESS": False, "EXTRA": "", "OUTPUT": dst_gpkg})


# ---------------------------------------------------------------- orchestration
def prepare_run(name, lat, lon, size_km=20, base_dir=None, allow_outside_calibration=False, refresh=False):
    """Create runs/<name>/ under base_dir (where config.json and lookup_landcover.csv live)."""
    base_dir = base_dir or os.getcwd()
    check_location(lat, lon, size_km, allow_outside_calibration)
    bbox, epsg = box_from_point(lat, lon, size_km)
    run_dir = os.path.join(base_dir, "runs", slugify(name))
    data = os.path.join(run_dir, "data")
    os.makedirs(data, exist_ok=True)
    paths = {k: os.path.join(data, v) for k, v in (
        ("dem", "dem.tif"), ("landcover", "landcover.tif"), ("canopy", "canopy.tif"),
        ("roads", "roads.geojson"), ("settlements", "settlements.gpkg"))}
    log = []

    def need(key):
        return refresh or not os.path.exists(paths[key])

    for key, urls in (("dem", copdem_urls(bbox)), ("landcover", worldcover_urls(bbox)),
                      ("canopy", hansen_urls(bbox))):
        if need(key):
            print("fetching %s ..." % key)
            info = fetch_remote_raster(urls, paths[key], bbox)
            log.append("%s: %s" % (key, "; ".join(info["tiles_used"])))
        else:
            log.append("%s: existing file used (not fetched)" % key)
    if need("roads"):
        print("fetching roads (Overpass) ...")
        n, used = fetch_roads(bbox, paths["roads"])
        log.append("roads: %d OSM ways, highway = motorway..tertiary (+links), via %s" % (n, used))
    else:
        log.append("roads: existing file used (not fetched)")
    if need("settlements"):
        print("deriving settlements from WorldCover class 50 ...")
        make_settlements(paths["landcover"], paths["settlements"], os.path.join(data, "built_binary.tif"))
        log.append("settlements: polygonized WorldCover class 50 (same class that already carries land-cover resistance)")
    else:
        log.append("settlements: existing file used")

    cfg = json.load(open(os.path.join(base_dir, "config.json"), encoding="utf-8"))
    cfg["target_crs"] = "EPSG:%d" % epsg
    cfg["inputs"] = {k: "data/" + os.path.basename(v) for k, v in paths.items()}
    cfg["workdir"] = "output/work"
    cfg["output_friction"] = "output/friction.tif"
    cfg["landcover_lookup"] = "lookup_landcover.csv"
    with open(os.path.join(run_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    shutil.copy(os.path.join(base_dir, "lookup_landcover.csv"), os.path.join(run_dir, "lookup_landcover.csv"))

    w, s, e, n = bbox
    with open(os.path.join(run_dir, "SOURCES.txt"), "w", encoding="utf-8") as f:
        f.write("AutoBox run '%s'  (%s)\n" % (name, datetime.date.today().isoformat()))
        f.write("centre lat/lon: %.5f, %.5f   size: %s km   UTM: EPSG:%d\n" % (lat, lon, size_km, epsg))
        f.write("box (W,S,E,N): %.5f, %.5f, %.5f, %.5f\n\n" % (w, s, e, n))
        f.write("\n".join(log) + "\n\n")
        f.write("Attribution: ESA WorldCover 2021 v200 (CC BY 4.0); Copernicus GLO-30 DEM (ESA/EU); "
                "Hansen et al. GFC-2024-v1.12; (c) OpenStreetMap contributors (ODbL).\n")
        f.write("Resistance values: Puyravaud et al. 2016 Table 1 (Nilgiri elephants) + author's choices.\n")
        f.write("STATUS: screening scenario only. Not validated. Not for planning decisions.\n")
    print("\nReady:", run_dir)
    print("Next (in the QGIS Python console):")
    print('  os.chdir(r"%s"); sys.argv = ["run.py"]; exec(open(r"%s").read())' %
          (run_dir, os.path.join(base_dir, "run.py")))
    return run_dir
