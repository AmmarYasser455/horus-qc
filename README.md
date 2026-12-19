<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo.svg" alt="Horus QC logo" width="120">
  </picture>
</p>

<h1 align="center">Horus QC</h1>

<p align="center">
  <b>Live topology checks and an edit log for building &amp; road digitising in QGIS</b><br>
  1 Check: problems appear while you edit · 2 Edit log: your saved work and daily target · 3 Coverage: find gaps in your map review
</p>

<p align="center">
  <img alt="QGIS" src="https://img.shields.io/badge/QGIS-3.22%E2%80%934.x-589632?style=flat-square&logo=qgis&logoColor=white">
  <img alt="Qt" src="https://img.shields.io/badge/Qt-5%20%26%206-41cd52?style=flat-square">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue?style=flat-square">
  <img alt="Tests" src="https://github.com/AmmarYasser455/horus-qc/actions/workflows/ci.yml/badge.svg">
</p>

---

## Install Horus QC in QGIS

Choose **[Beta](#install-the-beta)** for the [Coverage map](#3-coverage), automatic district switching with `sec`, logging across building layers and numbered grids. Choose **[Stable](#install-the-stable-release)** for the latest official release. Both use the same plugin ID, so installing one replaces the other in your current QGIS profile.

### Install the beta

1. Open **Plugins → Manage and Install Plugins… → Settings** in QGIS.
2. Check **Show also experimental plugins**.
3. Under **Plugin repositories**, click **Add…**. Enter `Horus QC Beta` in **Name** and paste this address into **URL**.

   ```text
   https://raw.githubusercontent.com/AmmarYasser455/horus-qc/beta/plugins.xml
   ```

4. Click **OK** and **Reload repositories**.
5. Open **All**, search for `Horus QC` and select it. Choose the **experimental** install option, or the **experimental** upgrade option if Horus is already installed.
6. Make sure **Horus QC** is checked in **Installed**. Press **Ctrl+Alt+H** to open it. Look for the **3 Coverage** tab to confirm the update.

**For future updates**, keep the repository enabled. Reload repositories, find **Horus QC** under **All** and choose the experimental upgrade when available. You only need to add the URL once.

**If you only see the stable version**, check that the beta repository is enabled, its URL ends in `/beta/plugins.xml`, and **Show also experimental plugins** is still checked. Reload repositories. If the repository is unavailable, check whether your network allows access to `raw.githubusercontent.com`.

### Install the stable release

1. To switch back from the beta, disable **Horus QC Beta** under **Plugins → Manage and Install Plugins… → Settings**.
2. In **Settings**, click **Add…** if you haven't already added the stable repository. Enter `Horus QC Stable` in **Name** and paste this address into **URL**.

   ```text
   https://raw.githubusercontent.com/AmmarYasser455/horus-qc/main/plugins.xml
   ```

3. Click **OK** and **Reload repositories**. Under **All**, search for `Horus QC` and install the stable version. If you already have the beta, choose the stable downgrade or reinstall option.

**Manual installation** is also available. Download the `horus_qc-x.y.z.zip` plugin asset from the [latest GitHub release](https://github.com/AmmarYasser455/horus-qc/releases/latest). In QGIS, open **Plugins → Manage and Install Plugins… → Install from ZIP**, select the downloaded file and click **Install Plugin**. The GitHub source code archives do not install as QGIS plugins.

## Overview

Horus QC is made for teams that **digitise and correct building footprints and roads from satellite imagery, one grid cell at a time**.

- **1 Check** lists the topology problems in your grid by type. Tick **Live** and the list follows your edits: problems in what you change appear by themselves, without pressing Check. Click a problem to zoom to it and read what to do.
- **2 Edit log** records every edit you save to your buildings and roads, with its time and grid cell, and counts them against your daily target.
- **3 Coverage** shows which parts of the current grid you have viewed up close. Click a tile or jump to the next unseen area.
- **Imagery** puts satellite imagery under your layers and switches between sources in one click: Esri World Imagery, plus Google, Bing or any imagery saved in your QGIS.
- **Google Earth** makes Google Earth Pro follow the QGIS map.

It's the QGIS successor of [OVC (Overlap Violation Checker)](https://github.com/AmmarYasser455/ovc), rewritten in pure PyQGIS, so there's **nothing to `pip install`** and it works offline.

| 1 Check | 2 Edit log | ⚙ Settings |
|---|---|---|
| <img src="docs/check-tab.png" width="260"> | <img src="docs/log-tab.png" width="260"> | <img src="docs/settings.png" width="260"> |

## How to use it

### 1 Check
1. Horus picks your **Buildings**, **Roads** and **Grid** layers by their names; change them if needed.
2. Select your grid cell on the map. **Area: Auto** checks your selected grid cells, or the map view if none are selected.
3. Press **▶ Check**, or tick **Live** (see below).
4. Problems are grouped by type, most serious first. Click one, or use **Previous / Next**, to zoom to it:
   - the feature is outlined in orange;
   - the other feature involved is dashed purple;
   - the problem spot is yellow.

   The box below the list explains the problem and **what to do**.
5. Not a real problem? Press **Ignore**. It stays hidden on the next check too.

**Live checks.** Tick **Live: show problems while I edit**. Horus first checks your area once, then, a moment after each edit, checks the buildings and roads you changed again (and the buildings next to a road you moved) and updates the list by itself:

- a new problem flashes red on the map and is added to the list;
- a problem you fixed leaves the list;
- deleting a feature removes its problems, and Ctrl+Z brings them back;
- the map never jumps away from where you are editing.

Every check runs live except **Road not connected to network**, which needs the whole road network: press Check for that one. Live stays on until you untick it, also after restarting QGIS.

**Hide marks**, next to *Live*, hides the problem dots on the map so you can see the imagery under them; the list keeps working.

**When QGIS won't save.** QGIS can refuse to save a layer and only say *Could not commit changes*: its own geometry checks found an overlap, or the database refused a new or deleted building. A moment after a refused save, Horus tells you why: it checks your unsaved buildings for what usually blocks a save (overlapping, duplicate or inside buildings, buildings across the grid edge or outside all grids, broken outlines), puts them on the Check tab, and translates QGIS's own message into plain words (a rule of the table, a lock, another editor, a lost connection). **Why?** in the message shows the details. Horus never saves, discards or changes your edits.

Edits left unsaved for long are the ones a database most often refuses, so after 15 minutes of unsaved building edits the Check tab reminds you to save.

### 2 Edit log
Every time you **save** your edits, Horus logs each building and road you added, changed or deleted, with the time, your name and the grid cell it lies in (the grid layer's display name, set in its *Layer Properties › Display*). Undone or discarded edits are never logged, and editing the same building twice counts it once.

- **The count** shows your progress towards the target, new / changed / deleted buildings and roads, and finished grids. It runs until you press **Start new count**, not until midnight. **Grid done** counts the selected grid cell, or the one at the map centre (press again to undo).
- **The target** is the buildings of your grids added up (the *Total* row of *Your grids*): two grids of 500 and 400 buildings make a target of 900, with no calculator and nothing to type in Settings. Without a dated grid, the number in ⚙ Settings is used.
- **Saved edits** lists each edit with its source layer, newest first. Double-click to find the feature in that source, even if the current Buildings file uses the same feature ID.
- **Your grids** lists the grids handed out to you in the last 24 hours, soonest to expire first:

  | # | Grid | Buildings | Edited | Left | Time left |
  |---|---|---|---|---|---|
  | List position | the grid's ID | its number of buildings, from the grid table | different buildings you saved in it since it was handed out | Buildings − Edited | until it expires (24 hours after its date) |

  A **Total** row adds up the grids still open and those handed out since the count started. It updates by itself when you save, when the grid table changes and every minute. Expired grids stay listed in grey for a day. Double-click a grid to zoom to it and select its row. The row number is separate from the grid ID. **Grid done** places a tick by the number. **Next open** skips finished and expired grids, wrapping to the top of the list. It never marks a grid done for you.

  Horus finds the **ID**, **date** and **buildings count** fields as soon as you choose your grid layer, from their names (for example `grid_no`, `date` / `تاريخ`, `buildings` / `عدد_المباني`) and their values (a date typed as text is recognised too). ⚙ Settings › *Your grids* shows what it found; change a field there only if it's wrong, and change the 24 hours there too. A date without a time starts at midnight. If the grid table has no count, Horus counts the buildings whose centre lies in the grid. If it has no date field, the grids on the map view are listed.
- **Export today's report** writes a CSV of the edits and a summary per grid (buildings and roads edited, buildings in the grid).

### One building layer per district

Load a single polygon layer named `sec`, the grid layer and the district building files. Open Horus and choose the grid layer on **Check**. With **Follow sec** on, double-clicking a row in **Edit log → Your grids** or pressing **Next open** switches the Buildings choice in Horus. With no grid selected, the grid under the map centre is used. Horus leaves QGIS's active editing layer alone.

Horus tests a point inside the grid against the district polygons. It compares district attributes to layer names, ignoring spaces, underscores, common prefixes such as `مركز` and `مباني`, and Arabic spelling variants such as `أبو` and `ابو`. Numeric codes are matched from code or district fields. With no unique match, open the grid, choose the right **Buildings** layer, press **Link…** once and save the QGIS project. **Unlink…** restores automatic matching.

Horus logs saves on every matched building layer while the panel is loaded, even after a switch or with **Follow sec** off. Each edit is assigned to the grid containing the edited feature. Small undated grid layers (up to 50 cells) stay listed across zooms with `sec` loaded. Larger undated layers list up to 50 cells in the map view.

**Moving to another computer.** ⚙ Settings › *Your edit log* › **Keep it in a folder…**: choose a USB stick or a shared drive. Your saved edits, your count and your settings are kept there (one file per editor, so a team can share a folder). On the other computer choose the same folder and your count continues where you left it. Nothing is lost when you switch: both logs are added together. An organisation can set the folder for everyone with the environment variable `HORUS_QC_LOG_FOLDER`.

### 3 Coverage

<p align="center"><img src="docs/coverage.png" width="395" alt="Coverage of a sample grid, with a map outline, tile legend, opacity slider and Next unseen area button"></p>

1. Choose the **Grid** layer on **Check**. Double-click a row in **Edit log → Your grids**, or select one grid polygon in QGIS.
2. Open **3 Coverage** and click **Start tracking**. Set **Count views at** to your preferred scale. At the default 1:1,000, a view at 1:500 counts and a view at 1:2,000 does not. Hold each view still for a second after rendering.
3. Use **Next unseen area** to move to an unvisited tile. When all tiles have been visited, the button targets remaining gaps in partial tiles. You can also click any tile. **Fit grid** returns to the overview.
4. Switch back to **Check** or **Edit log** and keep working. The Coverage tab shows your percentage. **Pause tracking** stops recording. Hiding the Horus panel suspends tracking until you show it again.

| Tile | Meaning |
|---|---|
| Coral with a dot | No sample in this tile has been on screen at the chosen scale. |
| Amber with a slash | Some samples have been on screen. |
| Teal | All samples in this tile have been on screen. |

The dark outline follows your current map view. Turn off **Map overlay** to see the imagery without tint, or adjust **Opacity**. Both controls leave tracking unchanged.

**What the percentage means.** Horus clips up to 100 tiles to the grid boundary and samples each tile. The estimate includes the viewed share of partial tiles and weights tiles by area. Repeated views count only once. Even 100% cannot verify that you inspected every building. Use **Grid done** yourself after reviewing the grid.

**Saved progress.** Horus stores coverage in your local QGIS settings, separate from the portable edit log. It saves a grid fingerprint and sample flags without coordinates or screenshots. Reopen the same grid and press **Start tracking** to resume. A new assignment date or changed boundary starts separate progress. **Reset…** asks before clearing coverage for just the selected grid and pauses tracking. Your saved edits and finished grids stay intact.

### ⚙ Settings
Your name, the target, live checks, where your edit log is kept, your grid layer's ID / date / buildings fields and how long a grid lasts, which problems to look for, and every threshold. You only need it to tune Horus to your project.

### Imagery
Press **Imagery** at the top of the panel and pick a source. Horus shows it under all your layers, one source at a time, and **Next imagery** (Vector › Horus QC, give it a shortcut in *Settings › Keyboard Shortcuts*) switches to the next one, so you can compare the imagery over the same building.

- **Esri World Imagery** is built in (free, with Esri's attribution).
- **Google, Bing or your organisation's imagery**: Horus lists every tile connection saved in QGIS. Add one once in the Browser panel: right-click **XYZ Tiles › New Connection…**, name it and paste the tile URL your team uses. Horus ships no Google or Bing addresses, so use them under the terms your organisation has with the provider.

### Google Earth Pro (experimental)
Open Google Earth Pro yourself first, then press **Google Earth** at the top of the panel: Google Earth Pro moves with the QGIS map. The camera is sent only when the map moves, so while it stands still you can pan Google Earth and use its history. You can give it a keyboard shortcut: **Settings › Keyboard Shortcuts**, search *Horus*.

The arrow next to the button chooses:
- **What to show in Google Earth**: your buildings, roads, grid cells (with their IDs) and the problems around the map view, with the selected problem highlighted. Compare your outlines with Google Earth's imagery and its history. What you edit appears without saving.
- **The imagery date**: Google Earth decides (its history slider), the newest imagery, or the imagery of a date you choose.

If Google Earth once fails to read the file (an antivirus scan at that moment), it stops refreshing that link until you refresh it by hand. Horus gives Google Earth fresh links every half minute while you move the map, so a stuck sync starts again by itself. On a **slow computer**, tick **Light mode for a slow computer** in the arrow menu: Google Earth reads the map once a second instead of three times, and fewer buildings and roads are sent.

For the quickest follow, set **Tools › Options › Navigation › Fly-To Speed** in Google Earth Pro to its fastest. It works through small files in a temporary folder on your computer. Google Earth reads them there; Horus sends nothing anywhere.

### Reference buildings (Google + Microsoft)
Press **Reference buildings** on the Check tab: Horus shows the Google Open Buildings and Microsoft building footprints for your selected grid cells (or the map view) as dashed outlines in a read-only layer, just above your imagery. Then **Check** adds two hints: *Reference sees a building you haven't drawn* (houses under trees or in fields) and *Reference sees several buildings in yours* (attached houses drawn as one).

- It reads only the part of the footprints file that covers your area (about 2 km tiles), in the background, and keeps each tile on your computer: the next time is instant and offline.
- The first time, Horus asks before downloading. The request tells the server (Source Cooperative) roughly which area you look at: if your work area is sensitive, check with your organisation first.
- The footprints come from AI on imagery of 2023-2024 (data of September 2024): newer houses are missing and attached houses are sometimes merged or split. Licences: Google Open Buildings CC BY 4.0, Microsoft ODbL. Horus shows them as a guide and never copies them into your data.
- Google's weak guesses are hidden: set the confidence in ⚙ Settings › *Reference buildings*.

## What it looks for (23 topology checks)

Everything is measured in **metres**, even when your data is in degrees (EPSG:4326).

| Buildings | Roads |
|---|---|
| Empty building · Invalid geometry · Outline crosses itself | Empty road · Invalid road line · Road crosses itself |
| Several buildings in one feature · Duplicate building | Several roads in one feature · Duplicate road |
| Building inside another · Overlapping buildings | Roads on top of each other |
| Thin overlap on a shared wall · Tiny gap between buildings | Road stops short of junction · Road runs past junction |
| Building on road · No road reaches this building (a house inside a block with no street or alley near it) | Dead end (T-junctions count as connected; road ends on the edge of your grid cells are fine) |
| Building crosses grid edge · Building outside all grids | Road not connected to network (Check only) |

## Privacy

Horus QC makes **no network requests** of its own, with one exception you start yourself: **Reference buildings** downloads the footprints of your area once, after asking (see above). Everything else runs locally on the layers in your project. When you show imagery, QGIS downloads the tiles of the area on screen from that imagery's provider; with the Google Earth sync on, Google Earth itself downloads imagery of the area you look at. The buildings, roads and problems Horus shows in Google Earth go through a file in a temporary folder on your computer: it is emptied when the sync stops and deleted when QGIS closes.

## Your data and database

Horus **never** adds or changes fields, tables or indexes, **never edits your features** and **never saves edits for you**. It only reads layers. The edit log is kept in a private file in your QGIS profile (or the folder you chose), with no geometry, coordinates or connection details: layers are stored as a hash of where they come from, features by their primary key, grid cells by their name. A test fails the build if code that could do otherwise is added.

## Development

For maintainers, increment the beta version in `horus_qc/metadata.txt`, keep `experimental=True`, run `python scripts/build_zip.py` and commit the new ZIP under `packages/` alongside `plugins.xml` and the source to `beta`. Keep the previous ZIP available for cached indexes. No release tag is needed.

```bash
# Windows (QGIS installed)
"C:\Program Files\QGIS 4.2.3\bin\python-qgis.bat" tests\run_tests.py

# Linux / CI
QT_QPA_PLATFORM=offscreen python3 tests/run_tests.py

# Build the installable ZIP (+ refresh plugins.xml)
python scripts/build_zip.py
```

CI runs the tests on QGIS 3.40 and 3.44 (Qt5) and the latest QGIS (Qt6).

```
horus_qc/
  core/        pure-PyQGIS engine: checks, edit log, settings (no UI)
  ui/          panel, settings window, map markers, live checks, Google Earth
  plugin.py    toolbar / menu wiring
tests/         engine + headless UI tests
```

### Releasing a new version

```bash
python scripts/bump_version.py 1.2.0 "Added X; fixed Y"   # version, changelog, plugins.xml
git commit -am "Release 1.2.0" && git tag v1.2.0
git push && git push origin v1.2.0
```

The tag builds the ZIP, creates the GitHub release and, once the `QGIS_PLUGIN_TOKEN` secret is set, publishes to **plugins.qgis.org**. To get the token, sign in to [plugins.qgis.org](https://plugins.qgis.org) with GitHub, upload the first ZIP with **Upload a plugin**, generate a token on the plugin's page, then run `gh secret set QGIS_PLUGIN_TOKEN --repo AmmarYasser455/horus-qc`.

## Credits

Overlap and road logic from [OVC](https://github.com/AmmarYasser455/ovc) by Ammar Yasser. MIT licensed.
