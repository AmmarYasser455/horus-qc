import unittest

from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsProject

from horus_qc.core.catalog import CHECKS, LIVE_CHECKS
from horus_qc.core.engine import run_job
from horus_qc.core.jobs import SCOPE_ALL, SCOPE_GRID_SELECTED, ScopeError, build_job, live_check
from horus_qc.core.settings import QcSettings
from tests.fixtures import BUILDINGS, GRID, ROADS, fid_of, make_layer


def settings():
    s = QcSettings()
    s.enabled_checks = set(CHECKS)  # everything, including off-by-default checks
    return s


def by_check(errors):
    out = {}
    for e in errors:
        out.setdefault(e.check, []).append(e)
    return out


class EngineTest(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        self.b = make_layer("building", BUILDINGS)
        self.r = make_layer("road", ROADS)
        self.g = make_layer("grid", GRID)

    def run_all(self, s=None, buildings=True, roads=True, grid=True, scope=SCOPE_ALL):
        job = build_job(s or settings(), self.b if buildings else None, self.r if roads else None,
                        self.g if grid else None, scope)
        return by_check(run_job(job))

    def names(self, errors, layer):
        return sorted({layer.getFeature(e.fid)["name"] for e in errors})

    def test_building_checks(self):
        e = self.run_all()
        n = lambda k: self.names(e.get(k, []), self.b)  # noqa: E731
        self.assertEqual(n("b_duplicate"), ["dup_b"])
        self.assertEqual(n("b_shared_wall"), ["wall_a"])  # reported on the smaller building
        self.assertEqual(n("b_overlap"), ["ovl_a"])
        self.assertEqual(n("b_contained"), ["inner"])
        self.assertEqual(n("b_gap"), ["gap_b"])
        self.assertEqual(n("b_self_intersection"), ["bowtie"])
        self.assertEqual(n("b_multipart"), ["multi"])
        self.assertEqual(n("b_on_road"), ["onroad"])
        self.assertEqual(n("b_crosses_grid"), ["edge"])
        self.assertEqual(n("b_outside_grid"), ["onroad"])
        self.assertNotIn("clean", sum((n(k) for k in e if k.startswith("b_")), []))

    def test_road_checks(self):
        e = self.run_all(buildings=False)
        n = lambda k: self.names(e.get(k, []), self.r)  # noqa: E731
        self.assertEqual(n("r_duplicate"), ["main_dup"])
        self.assertEqual(n("r_undershoot"), ["undershoot"])
        self.assertEqual(n("r_overshoot"), ["overshoot"])
        self.assertIn("island", n("r_isolated"))
        self.assertEqual(n("r_self_intersection"), ["loop"])
        dead = n("r_dead_end")
        self.assertIn("t_junction", dead)  # its far end, not the T-junction end
        t_errs = [x for x in e["r_dead_end"] if x.fid == fid_of(self.r, "t_junction")]
        self.assertEqual(len(t_errs), 1, "T-junction end must count as connected")
        self.assertNotIn("main", dead)

    def test_geographic_crs_gives_same_results(self):
        proj = self.run_all(roads=False, grid=False)
        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        from qgis.core import QgsCoordinateTransform, QgsFeature, QgsVectorLayer

        ct = QgsCoordinateTransform(self.b.crs(), wgs, QgsProject.instance())
        lyr = QgsVectorLayer("MultiPolygon?crs=EPSG:4326&field=name:string(20)", "b4326", "memory")
        feats = []
        for f in self.b.getFeatures():
            g = f.geometry()
            g.transform(ct)
            nf = QgsFeature(lyr.fields())
            nf.setGeometry(g)
            nf["name"] = f["name"]
            feats.append(nf)
        lyr.dataProvider().addFeatures(feats)
        QgsProject.instance().addMapLayer(lyr)
        geo = by_check(run_job(build_job(settings(), lyr, None, None, SCOPE_ALL)))
        self.assertEqual({k: len(v) for k, v in proj.items()}, {k: len(v) for k, v in geo.items()})

    def test_grid_scope_requires_selection(self):
        with self.assertRaises(ScopeError):
            build_job(settings(), self.b, None, self.g, SCOPE_GRID_SELECTED)
        self.g.selectAll()
        e = by_check(run_job(build_job(settings(), self.b, self.r, self.g, SCOPE_GRID_SELECTED)))
        self.assertNotIn("onroad", self.names(e.get("b_on_road", []), self.b))  # outside the cell

    def test_live_check(self):
        self.b.startEditing()
        fid = fid_of(self.b, "clean")
        g = self.b.getFeature(fid).geometry()
        g.translate(195, 0)  # now overlaps dup_a / dup_b
        self.b.changeGeometry(fid, g)
        errs = live_check(settings(), self.b, self.r, self.g, building_fids={fid})
        self.assertTrue(any(x.check in ("b_overlap", "b_duplicate", "b_contained") for x in errs), [x.check for x in errs])
        self.b.rollBack()

    def test_only_topology_checks(self):
        self.assertEqual(set(CHECKS) & {"b_tiny", "b_huge", "b_not_square", "b_spike", "b_road_setback",
                                        "c_new", "c_removed", "r_short"}, set())
        found = {k for k in self.run_all()}
        self.assertNotIn("b_tiny", found)  # 'tiny', 'wobbly' and 'spike' are clean topology

    def test_live_check_runs_every_local_check(self):
        # whole-network roads and the reference hints (they need the reference loaded) run with Check only
        self.assertEqual(LIVE_CHECKS, set(CHECKS) - {"r_isolated", "b_ref_missing", "b_ref_split"})
        self.b.startEditing()
        fid = fid_of(self.b, "edge")
        errs = live_check(settings(), self.b, self.r, self.g, building_fids={fid})
        self.assertEqual({x.check for x in errs}, {"b_crosses_grid"})
        self.r.startEditing()
        rid = fid_of(self.r, "t_junction")
        errs = live_check(settings(), self.b, self.r, self.g, road_fids={rid})
        self.assertEqual([x.check for x in errs], ["r_dead_end"])  # its far end
        self.b.rollBack()
        self.r.rollBack()

    def test_live_dead_end_at_the_work_area_border_is_fine(self):
        rid = fid_of(self.r, "t_junction")
        cell = QgsGeometry.fromWkt("POLYGON((0 150, 100 150, 100 250, 0 250, 0 150))")  # ends on its border
        errs = live_check(settings(), None, self.r, self.g, road_fids={rid}, area=[cell])
        self.assertEqual(errs, [])

    def test_ignored_errors_are_marked(self):
        e = self.run_all()
        key = e["b_multipart"][0].key
        job = build_job(settings(), self.b, None, None, SCOPE_ALL, ignored={key})
        multi = [x for x in run_job(job) if x.check == "b_multipart"]
        self.assertEqual(multi[0].status, "ignored")

    def test_ignored_pair_stays_ignored_from_either_side(self):
        dup = self.run_all()["b_duplicate"][0]
        self.assertEqual(len(dup.keys), 2)
        other_side = dup.keys[1]  # how a live check on the other building reports it
        job = build_job(settings(), self.b, None, None, SCOPE_ALL, ignored={other_side})
        self.assertEqual([x.status for x in run_job(job) if x.check == "b_duplicate"], ["ignored"])


if __name__ == "__main__":
    unittest.main()


class RoadAccess(unittest.TestCase):
    """A house packed inside a block with no road near it: an alley is probably missing."""

    def setUp(self):
        from tests.fixtures import sq

        QgsProject.instance().removeAllMapLayers()
        block = {}
        for row in range(3):
            for col in range(3):  # 3 x 3 houses of 10 m, wall to wall, from (0, 0) to (30, 30)
                block["h%d%d" % (row, col)] = sq(col * 10, row * 10, 10)
        block["lone"] = sq(200, 100, 10)  # on its own in the fields, far from any road
        self.b = make_layer("building", block)
        # the street runs 4 m south of the block: the bottom row has a road, the middle row is 14 m away
        self.roads = {"street": "LINESTRING(-50 -4, 300 -4)"}
        self.r = make_layer("road", self.roads)

    def run_access(self, s=None):
        s = s or settings()
        s.enabled_checks = {"b_no_access"}
        return [e for e in run_job(build_job(s, self.b, self.r, None, SCOPE_ALL)) if e.check == "b_no_access"]

    def test_the_middle_house_has_no_road(self):
        errs = self.run_access()
        names = sorted(self.b.getFeature(e.fid)["name"] for e in errs)
        # the two upper rows (14 and 24 m from the street, all with 3+ neighbours); not the bottom row (4 m),
        # not the lone house (no neighbours, so not a missing alley)
        self.assertEqual(names, ["h10", "h11", "h12", "h20", "h21", "h22"])
        middle = next(e for e in errs if self.b.getFeature(e.fid)["name"] == "h11")
        self.assertIn("No road within 6 m", middle.message)
        self.assertIn("the nearest road is 14 m away", middle.message)
        self.assertEqual(middle.extra["neighbours"], 8)
        self.assertEqual(middle.definition.title, "No road reaches this building")

    def test_an_alley_solves_it(self):
        before = {e.fid for e in self.run_access()}
        self.assertIn(fid_of(self.b, "h11"), before)
        self.r = make_layer("road", dict(self.roads, alley="LINESTRING(15 -4, 15 15)"))  # up to the middle house
        after = {e.fid for e in self.run_access()}
        self.assertNotIn(fid_of(self.b, "h11"), after)

    def test_distance_setting(self):
        s = settings()
        s.road_access_m = 15.0  # the middle row's 14 m is now close enough
        names = sorted(self.b.getFeature(e.fid)["name"] for e in self.run_access(s))
        self.assertNotIn("h11", names)
        self.assertIn("h21", names)  # the top row is 24 m away

    def test_runs_live_and_needs_a_road_layer(self):
        self.assertIn("b_no_access", LIVE_CHECKS)
        s = settings()
        s.enabled_checks = {"b_no_access"}
        self.assertEqual(run_job(build_job(s, self.b, None, None, SCOPE_ALL)), [])  # no road layer: no guesses
        errs = live_check(s, self.b, self.r, building_fids={fid_of(self.b, "h11")})
        self.assertEqual([e.fid for e in errs if e.check == "b_no_access"], [fid_of(self.b, "h11")])
