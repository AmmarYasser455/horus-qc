# Changelog

## 2.3.0 (2026-12-08)

### Added
- **Your target from your grids**: *Your grids* has a **Total** row, and the target is the buildings of your grids added up (grid 5 with 500 and grid 4 with 400 make 900). No calculator, nothing to type in Settings. Without a dated grid, the number in Settings is used.
- **Why wasn't it saved?** When QGIS refuses to save your buildings (its geometry checks, or the database refusing a new, changed or deleted building), Horus says why a moment later: overlapping, duplicate or inside buildings and buildings across the grid edge in your unsaved edits go to the Check tab, and QGIS's own message is put in plain words. Horus never touches the edits.
- A reminder on the Check tab after 15 minutes of unsaved building edits.
- **Your edit log in a folder you choose** (USB stick or shared drive): your count, saved edits and settings continue on another computer. Both logs are added together when you switch, so nothing is lost. `HORUS_QC_LOG_FOLDER` sets it for a whole organisation.
- **Light mode for a slow computer** in the Google Earth menu.

### Changed
- **Grid fields are found as soon as you choose the grid layer**, also from their values (dates typed as text), and ⚙ Settings shows them filled in.
- **Hide marks** moved up, next to *Live*.
- **Google Earth sync**: a link stuck after one failed read starts again by itself (fresh links every half minute while the map moves); unchanged files are no longer rewritten, layers are rebuilt less often, and the camera waits longer for a busy Google Earth.

### Removed
- **Base hint** (the roof-to-base ghost and floor ladder) and its menu actions.

## 2.2.0 (2026-12-05)

### Added
- **Google Earth shows your layers**: buildings, roads, grid cells with their IDs and the problems around the map view, with the selected problem highlighted (Google Earth ▾ menu to choose).
- **Google Earth imagery date**: Google Earth decides, newest imagery, a date you choose, or winter imagery (long shadows show narrow alleys).
- **Base hint**: a dashed ghost of the selected building where its base should be, from a lean you pick once; the **floor ladder** shows 1, 2, 3… floors at once, numbered, for villages where every house has its own height. Horus never moves a building.
- **Seeing alleys**: Shadow boost (stronger contrast on your imagery) and Blink compare (the top imagery see-through and back), in the Imagery ▾ menu.
- **Check: No road reaches this building**: a house packed inside a block with no road within 6 m, so an alley is probably missing. Runs live.
- **Reference buildings (Google + Microsoft)**: footprints for your grid cells as dashed outlines, downloaded once per area after asking, kept on your computer; with Check hints *Reference sees a building you haven't drawn* and *Reference sees several buildings in yours*. Uses the QGIS proxy; can be switched off in Settings or for a whole organisation with HORUS_QC_NO_NETWORK=1. This is the only thing Horus downloads.

### Changed
- Google Earth follows the map faster (camera read every 0.3 s instead of 1 s).

### Fixed
- Pressing Google Earth after Google Earth was closed now opens it again (it only opened once per QGIS session).

## 2.1.0 (2026-12-04)

### Changed
- **The edit count no longer resets at midnight.** It runs from the moment you press **Start new count** (Edit log tab), so work that goes past midnight stays in one count. The box shows when the count started ("Since 4 Dec 20:00"); the list of saved edits, *Grids done* and the exported report follow the same start. Your saved edits are never deleted: the log keeps them.
- **Problem marks are drawn on the map**, like Topology Checker Pro: the same dots coloured by severity, but no *Horus QC errors* layer in the Layers panel or in your project. The layer left by 2.0 is removed when a project opens.

### Added
- **Hide marks / Show marks** button on the Check tab, to see the imagery under the dots. The list keeps working while they are hidden, and Horus remembers your choice. Also in Vector › Horus QC › *Show/hide problem marks*, where you can give it a shortcut.

### Kept when you update
- What you saved today keeps counting: the first count starts at today's midnight. Grids marked done keep counting too.

## 2.0.0 (2026-11-30)

Horus now does three things: topology checks, an edit log and Google Earth.

### Added
- **Live checks** (tick *Live* on the Check tab): a moment after each edit, the buildings and roads you changed, and the buildings next to a changed road, are checked again and the problem list updates by itself. The map stays where you are editing. Deleted features take their problems with them, undo brings them back, and new features keep their problems after saving. Every check runs live except *Road not connected to network*, which needs the whole network (press Check for it).
- **Edit log** tab: every saved edit to your buildings **and roads**, with its time, your name and its grid's ID; the daily target can count buildings or buildings and roads; *Grid done* uses the selected cell or the one at the map centre; double-click an edit to zoom to it; CSV report with a per-grid summary.
- **Your grids** (Edit log tab): the grids handed out in the last 24 hours, read from the grid layer's ID, date and buildings-count fields, with buildings, buildings you edited, buildings left and time left before the grid expires. It updates by itself; expired grids stay listed in grey for a day. Fields are found by their names or chosen in Settings; without a count field Horus counts the buildings whose centre lies in each grid, once per building.
- **Imagery** at the top of the panel: satellite imagery under your layers, one source at a time. Esri World Imagery is built in; Google, Bing and any other imagery come from the XYZ tile connections saved in QGIS (Horus ships no Google or Bing addresses). *Next imagery* (menu action, give it a shortcut) switches between them to compare the same spot.
- **Google Earth** button at the top of the panel (also in the Vector › Horus QC menu, where you can give it a shortcut). A *Live checks on/off* menu action too.
- *Ignore* now also hides a pair problem when a live check reports it on the other feature of the pair.

### Removed
- **Review mode**: walking through buildings, roof-to-base moves with 1–9, the lean (K), approve / skip / flag keys, group moves (G) and review marks.
- Checks that are not topology: building too small, building unusually large, corners almost square, spike in the outline, building very close to road, very short road piece, and possible new or demolished buildings from a reference layer.

### Kept when you update
- Your settings (your name moves to *Your name* under *Your day*), the problems you ignored, finished grids and today's saved-edit counts. Settings only used by the removed features are cleaned out of your QGIS profile.

## 1.2.1 (2026-11-29)

- Safer error handling, as asked by the plugins.qgis.org security scan. No change in how Horus works.

## 1.2.0 (2026-11-29)

- Home-row review keys (A S D F G H J K L) that win over QGIS shortcuts during review; group moves (G); counts of saved edits and finished grids; possible new and demolished buildings from a reference layer; Google Earth Pro follows the map (J, experimental). Review marks are kept in a private file on your computer: Horus no longer adds fields to layers. Faster on large layers.

## 1.1.0 (2026-11-20)

- Simpler panel: two tabs (1 Check, 2 Review) with one big button each, problems grouped by type, and all options in a Settings window. Removed the automatic Fix buttons.

## 1.0.1 (2026-11-20)

- Review mode: the highlight now follows the building after Ctrl+Z / redo and edits made with other tools.

## 1.0.0 (2026-11-20)

First release.

- 28 checks (17 building, 11 road), measured in metres on any CRS
- Overlaps classified as duplicate / inside / overlap / shared-wall sliver; hairline gaps
- Building-on-road, set-back, grid-edge and outside-grid checks
- Road undershoot / overshoot / dead end / isolated piece / duplicate / short segment
- 16 one-click, undoable fixes (untangle bow-tie, cut overlap, snap wall, orthogonalize, remove spikes, snap undershoot, trim overshoot, …)
- Review mode: serpentine queue, E/F/N/Q keys, roof-to-base shift by floors (1–9), WASD nudge, daily target, status fields, daily report
- Instant check after every edit
- Background processing, error marker layer, CSV / GeoPackage export, ignore list saved in the project
- QGIS 3.22+ (Qt5) and QGIS 4 (Qt6)
