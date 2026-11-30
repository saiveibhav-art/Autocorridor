# AutoCorridor: tester guide

Thank you for trying this. The goal of testing is to find where a **new user gets stuck**, so please follow the steps as written and tell us exactly where it goes wrong. You do not need to be an ecologist or a programmer, but you do need to be comfortable pasting a few lines of text into QGIS.

> **Important:** AutoCorridor is an experimental **screening tool**. Its results are **not validated** against animal movement data. The resistance values come from one elephant study in southern India plus the author's own choices. Please do **not** use the output for planning or conservation decisions, and do not present it as a real corridor map.

## 1. What it does (in one paragraph)
Give it a latitude and longitude. It downloads elevation, land cover, tree cover and OpenStreetMap roads for a square box around the point (20 km by default), turns them into a "friction" map (how hard it is for an animal to cross each 30 m cell), finds patches of tree cover ("cores"), and computes a least-cost route and a wider corridor between neighbouring cores. Results are saved as files and added to your QGIS project.

## 2. Before you start (checklist)

| Need | Details |
|---|---|
| **QGIS 3.34 (LTR)** | Tested on **Windows** with the standalone installer. Other versions, macOS and Linux are **untested**; they may work. |
| **Internet connection** | The tool reads files directly from public servers (ESA WorldCover and Copernicus DEM on Amazon, Hansen forest data on Google, roads from OpenStreetMap's Overpass service). Strict firewalls or proxies may block this. |
| **Disk space** | Small: the author's `runs/<site>` folder for a 20 km box was about **31 MB**, including the downloaded data and all outputs. Larger boxes (up to the 40 km limit) should take more, roughly in proportion to area (not measured). Please tell us the size of yours. |
| **Memory and time** | The tool ran successfully on an **8 GB RAM laptop** (see "Tested on" below). Exact run times were not recorded: the friction build took a few minutes and the link step several minutes for 31 cores. Machines with less than 8 GB of RAM are untested; please report what you see. |
| **A location in India** | The tool **refuses** points outside a rough bounding box of India, because its resistance values come from one study in southern India and do not transfer elsewhere. |
| **Nothing to install** | No extra Python packages are needed; it uses what comes with QGIS. No GitHub account is needed to try it. |
| **Skills** | Opening a folder, copying a folder path, and pasting lines into the QGIS Python console. |

**Tested on:** a Windows 64-bit laptop with an AMD Ryzen 3 7330U processor (2.3 GHz), 8 GB RAM (7.3 GB usable), integrated AMD Radeon graphics and about 95 GB of free disk space, running QGIS 3.34. No dedicated graphics card is needed. Nothing else has been tested yet, which is exactly why your report is useful.

We have only tested with a folder path **without spaces** (for example `C:\autocorridor`). Please use a simple path too.

## 3. Step by step

### Step 1: Get the code
1. On the repository page, click **Code → Download ZIP**.
2. Unzip it somewhere simple (for example `C:\autocorridor`).
3. Open the unzipped folder and check that you can see `autobox.py`, `quickstart.py`, `linkages.py` and `config.json` **directly inside it**. (Some unzip tools create a folder inside a folder; the folder that contains `autobox.py` is the one you need.)

### Step 2: Open the QGIS Python console
In QGIS go to **Plugins → Python Console** (shortcut Ctrl+Alt+P).

> **Tip:** paste **one line at a time** and press Enter after each. Do not paste several lines at once; the console can misread them.

### Step 3: First call (data, friction map, core-size table)
Replace the path in the first line with your own folder (the one from Step 1), keeping the `r` and the quotation marks:

```python
CODE = r"C:\autocorridor"
```
```python
exec(open(CODE + r"\quickstart.py", encoding="utf-8").read())
```
```python
quickstart("my_site", 12.80, 77.60, base_dir=CODE)
```

`"my_site"` is any name you like (letters and numbers). `12.80, 77.60` is latitude, longitude (this example is near Bangalore). It prints progress messages (`fetching dem ...`, `fetching landcover ...`, and so on) and then a table of how many tree-cover patches exist at different minimum sizes. This can take several minutes; please do not close QGIS.

### Step 4: Choose the minimum core size
The table shows how many habitat patches remain if you only count patches above a minimum area (in hectares). **Choosing this number is a scientific decision** and should come from a source (for example a species' habitat requirements). For a first test, use the example value below, and remember it is only for testing the software.

### Step 5: Second call (links between cores, layers in QGIS)
```python
quickstart("my_site", 12.80, 77.60, base_dir=CODE, min_ha=100)
```
It prints each link as it is computed, then the five highest-cost links, and adds four layers to your QGIS project.

### Step 6: Look at the results
All files are in `runs\my_site\output`. In QGIS you will find these layers:

| Layer | What it shows |
|---|---|
| **friction** | How hard each 30 m cell is to cross (higher = harder). Style it as "Singleband pseudocolor" to see it. |
| **cores** | The habitat patches used (each has a number). |
| **link paths** | A line for each least-cost link between two neighbouring cores. |
| **corridor count** | How many link corridors cover each cell. |

The file `linkages.csv` (opens in Excel or Notepad) lists every link: the two core numbers and areas, the cost, the length in km, and the corridor area.

**How to read it:** costs are in "friction units x cells" and are **only comparable within one run**. A high-cost link means two patches are poorly connected *in this model*. It does not mean animals use or avoid anything.

## 4. A check you can do (so we know it works on your machine)
Running the example location `12.80, 77.60` with a 20 km box and `min_ha=25` should give:

- **5,504** tree-cover patches, of which **31** are at least 25 ha, and the largest patch is about **2,390 ha**
- **72** neighbouring pairs, of which **1** link is dropped, leaving **71 links**

The land-cover numbers should be identical; road data (OpenStreetMap) changes over time, so costs may differ slightly. If your numbers are very different, please tell us.

## 5. If something goes wrong

| What you see | What to do |
|---|---|
| `No module named 'autobox'` | The folder in `CODE` is wrong. It must contain `autobox.py`. Fix the path and rerun from the `CODE = ...` line. |
| `Overpass request failed ... Bad Gateway` (or similar) | The free road-data server is busy. The tool already retries other servers. Wait a few minutes and run the same call again; data already downloaded is reused. |
| `... is locked (probably loaded in QGIS)` or `Permission denied` | A result file is open in your QGIS project. Remove those layers from the Layers panel and rerun, or use the `_v2` file the tool wrote instead. |
| `No such file or directory: 'output/...'` | You are in the wrong folder. Start again from the `CODE = ...` line, or run `import os; os.chdir(r"...\runs\my_site")`. |
| `This location is outside the rough India bounding box` | This is intentional (see Section 2). |
| `No major roads found` / `No built-up cells` | The box has none of these, and the tool currently needs at least some. Try another location. |
| `name '...' is not defined` | QGIS was restarted. Run the `CODE = ...` and `exec(...)` lines again. |
| Nothing seems to happen | Some steps take several minutes. Look for new messages before assuming it is stuck. |

## 6. What to send back
Please report on the repository's **Issues** page (or to whoever sent you this guide). Copy and fill in:

```
Operating system and QGIS version:
Location tried (lat, lon) and box size:
Did Step 3 finish? How long did it take? 
Did Step 5 finish? How long did it take?
Size of the runs/<site> folder:
Did the check in Section 4 match? (yes / no / numbers I got)
Where did you get stuck, or what was confusing? (copy the full error text)
Anything in this guide that was wrong or unclear:
```

A screenshot of the QGIS map with the layers is very welcome.

## 7. Please be careful with
- **Sensitive species locations.** Do not publish exact locations or maps for species at risk from poaching or persecution.
- **How you describe the output.** It is a modelled scenario, not a finding.
- **Data credits.** If you share a result, keep the attributions listed in `SOURCES.txt` (inside your run folder): ESA WorldCover (CC BY 4.0), Copernicus DEM, Hansen et al. forest data and OpenStreetMap (ODbL).

Thank you for testing.
