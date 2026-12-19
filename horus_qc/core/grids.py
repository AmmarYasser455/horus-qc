"""Your grids: which cells are active, when they expire and how many buildings they hold.

A grid cell has an ID field, a date field (the time it was handed out) and usually a field
with its number of buildings. It expires a fixed number of hours (24 by default) after
that date; a date without a time starts at midnight. Without a count field, Horus counts
the buildings itself: a building belongs to the one cell that holds its centre.
"""

import datetime
from dataclasses import dataclass

from qgis.core import QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsProject, QgsRectangle

from .geomutils import safe_point
from .store import _no_geometry as no_geometry, key_of

# field names tried in order (lower case); names containing these parts come next
ID_NAMES = ("grid_id", "gridid", "grid_no", "grid_num", "grid_code", "grid", "cell_id", "id", "no", "num",
            "number", "code", "name", "رقم", "رقم_الشبكة", "كود")
ID_PARTS = ("grid", "id", "no", "num", "code", "رقم")
DATE_NAMES = ("date", "grid_date", "assigned", "assign_date", "start", "start_date", "datetime", "time",
              "التاريخ", "تاريخ")
DATE_PARTS = ("date", "time", "assign", "start", "تاريخ")
COUNT_NAMES = ("buildings", "building_count", "buildings_count", "bldg_count", "bldgs", "n_buildings",
               "num_buildings", "no_buildings", "count", "cnt", "total", "عدد_المباني", "المباني", "عدد")
COUNT_PARTS = ("build", "bldg", "bld", "count", "cnt", "house", "مبان", "منشا", "منشآ", "عدد")
DATE_SAMPLE = 50  # values read to recognise a date kept as text
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
                "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d %H:%M", "%Y/%m/%d")
SHOW_EXPIRED_HOURS = 24  # expired cells stay listed this long, greyed out
MAX_UNDATED = 50  # without a date field: cells on the map view, at most this many


@dataclass
class GridCell:
    fid: int
    label: str
    start: object = None  # datetime, or None without a date
    expires: object = None
    buildings: int = 0
    from_table: bool = False  # buildings read from the grid's count field, not counted
    edited: int = 0
    key: str = ""
    done: bool = False

    def left(self, now):
        """Time left as a timedelta (negative once expired), or None without a date."""
        return None if self.expires is None else self.expires - now


def detect_fields(layer, id_name="", date_name="", count_name=""):
    """(ID, date, building count) field names: the chosen ones if they exist, else guessed; '' if none."""
    if layer is None:
        return "", "", ""
    fields = layer.fields()
    names = fields.names()
    lower = {n.lower(): n for n in names}

    def pick(chosen, exact, parts, accept, taken):
        if chosen and chosen in names:
            return chosen
        for want in exact:
            if want in lower and lower[want] not in taken and accept(lower[want]):
                return lower[want]
        for n in names:
            if n not in taken and any(p in n.lower() for p in parts) and accept(n):
                return n
        return ""

    def is_date(name):
        kind = fields.field(name).typeName().lower()
        return "date" in kind or "time" in kind

    def is_number(name):
        return fields.field(name).isNumeric()

    def looks_like_dates(name):
        """A text field whose values read as dates (a grid table filled from a spreadsheet)."""
        if fields.field(name).isNumeric():
            return False
        idx = fields.indexOf(name)
        req = QgsFeatureRequest().setSubsetOfAttributes([idx]).setLimit(DATE_SAMPLE * 4)
        req.setFlags(no_geometry())
        seen = read = 0
        for f in layer.getFeatures(req):
            value = f.attribute(idx)
            if value is None or str(value).strip() in ("", "NULL"):
                continue
            seen += 1
            read += start_of(value) is not None
            if seen >= DATE_SAMPLE:
                break
        return seen > 0 and read >= 0.8 * seen

    typed = [n for n in names if is_date(n)]
    date_field = (date_name if date_name in names else "") \
        or pick("", DATE_NAMES, DATE_PARTS, is_date, ()) or (typed[0] if typed else "") \
        or pick("", DATE_NAMES, DATE_PARTS, looks_like_dates, ()) \
        or next((n for n in names if looks_like_dates(n)), "") \
        or pick("", DATE_NAMES, DATE_PARTS, lambda n: True, ())
    count_field = pick(count_name, COUNT_NAMES, COUNT_PARTS, is_number, {date_field})
    id_field = pick(id_name, ID_NAMES, ID_PARTS, lambda n: True, {date_field, count_field})
    return id_field, date_field, count_field


def start_of(value):
    """The date/time a cell was handed out, from a QDateTime, QDate, datetime or text; None if unreadable."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, datetime.date):
        return datetime.datetime(value.year, value.month, value.day)
    to_dt = getattr(value, "toPyDateTime", None)
    if to_dt is not None and getattr(value, "isValid", lambda: True)():
        return to_dt().replace(tzinfo=None)
    to_d = getattr(value, "toPyDate", None)
    if to_d is not None and getattr(value, "isValid", lambda: True)():
        d = to_d()
        return datetime.datetime(d.year, d.month, d.day)
    text = str(value).strip()
    if not text or text.upper() == "NULL":
        return None
    text = text.replace("Z", "").split(".")[0].split("+")[0]
    for fmt in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def cell_label(feature, id_field):
    value = feature.attribute(id_field) if id_field else None
    return "#%d" % feature.id() if value is None or str(value) in ("", "NULL") else str(value)


def _count_value(feature, count_field):
    """The cell's number of buildings from its count field, or None if it holds no number."""
    if not count_field:
        return None
    try:
        value = feature.attribute(count_field)
        return None if value is None or str(value) in ("", "NULL") else int(float(value))
    except (TypeError, ValueError):
        return None


def _cell(feature, id_field, count_field, pk, start=None, hours=24):
    expires = start + datetime.timedelta(hours=hours) if start is not None else None
    count = _count_value(feature, count_field)
    return GridCell(feature.id(), cell_label(feature, id_field), start, expires,
                    count or 0, count is not None, key=key_of(feature, pk))


def my_cells(grid, id_field, date_field, hours, now, view_rect=None, count_field=""):
    """The cells to show: handed out within the last ``hours`` (and recently expired ones).

    Without a date field: the cells on the map view (``view_rect``, grid CRS).
    Returns [(GridCell, geometry in grid CRS)], soonest to expire first; ``buildings`` is
    read from ``count_field`` where it holds a number (see ``count_buildings`` for the rest).
    """
    if grid is None:
        return []
    pk = grid.primaryKeyAttributes()
    out = []
    if date_field:
        oldest = now - datetime.timedelta(hours=hours + SHOW_EXPIRED_HOURS)
        for f in grid.getFeatures():
            start = start_of(f.attribute(date_field))
            if start is None or start < oldest or start > now + datetime.timedelta(days=1) or not f.hasGeometry():
                continue
            out.append((_cell(f, id_field, count_field, pk, start, hours), QgsGeometry(f.geometry())))
        out.sort(key=lambda cg: (cg[0].expires, cg[0].label))
    elif view_rect is not None:
        req = QgsFeatureRequest().setFilterRect(view_rect)
        for f in grid.getFeatures(req):
            if f.hasGeometry() and len(out) < MAX_UNDATED:
                out.append((_cell(f, id_field, count_field, pk), QgsGeometry(f.geometry())))
        out.sort(key=lambda cg: cg[0].label)
    return out


def next_open(cells, current_fid, now):
    """Next available row in list order, wrapping once and never returning the current grid."""
    start = next((i + 1 for i, (c, _) in enumerate(cells) if c.fid == current_fid), 0)
    for offset in range(len(cells)):
        i = (start + offset) % len(cells)
        cell = cells[i][0]
        if cell.fid == current_fid or cell.done or (cell.expires is not None and cell.expires <= now):
            continue
        return i
    return None


def count_buildings(cells, grid_crs, buildings):
    """Count the buildings of cells without a number in their count field (unsaved edits included).

    Each building is counted once, in the cell holding its centre (the lowest feature id
    wins when the centre lies exactly on a shared border).
    """
    todo = sorted(((c, g) for c, g in cells if not c.from_table), key=lambda cg: cg[0].fid)
    if buildings is None or not todo:
        return
    tx = QgsCoordinateTransform(grid_crs, buildings.crs(), QgsProject.instance())
    shapes, area = [], QgsRectangle()
    area.setMinimal()
    for cell, geom in todo:
        g = QgsGeometry(geom)
        try:
            g.transform(tx)
        except Exception:  # a cell the buildings CRS can't hold has no buildings
            g = QgsGeometry()
        cell.buildings = 0
        if g.isNull() or g.isEmpty():
            continue
        engine = QgsGeometry.createGeometryEngine(g.constGet())
        engine.prepareGeometry()
        shapes.append((cell, g.boundingBox(), engine))
        area.combineExtentWith(g.boundingBox())
    if not shapes:
        return
    req = QgsFeatureRequest().setFilterRect(area).setNoAttributes()
    for f in buildings.getFeatures(req):
        if not f.hasGeometry():
            continue
        p = safe_point(f.geometry())
        if p.isNull():
            continue
        pt = p.asPoint()
        for cell, box, engine in shapes:
            if box.contains(pt) and engine.intersects(p.constGet()):
                cell.buildings += 1
                break


def time_left_text(left):
    """'5 h 20 min', '35 min', 'expired', or '' without a date."""
    if left is None:
        return ""
    minutes = int(left.total_seconds() // 60)
    if minutes <= 0:
        return "expired"
    h, m = divmod(minutes, 60)
    return "%d h %02d min" % (h, m) if h else "%d min" % m


def counted_cells(cells, now, since):
    """The cells that make your target: still open, or handed out since the count started.

    ``cells`` are GridCells (or (GridCell, geometry) pairs); ``since`` is a datetime.
    Cells without a date (grids found on the map view) never make a target.
    """
    out = []
    for cell in cells:
        cell = cell[0] if isinstance(cell, tuple) else cell
        if cell.start is None:
            continue
        if cell.left(now).total_seconds() > 0 or cell.start >= since:
            out.append(cell)
    return out
