"""Satellite imagery: Esri built in, Google / Bing / others from the tile connections saved in QGIS."""

import unittest

from qgis.core import QgsProject, QgsSettings

from horus_qc.ui.imagery import ESRI, PROPERTY, Imagery, layer_uri, saved_connections, sources
from tests.fixtures import BUILDINGS, make_layer

SAT = "Satellite (team)"


class ImageryTest(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().removeAllMapLayers()
        s = QgsSettings()
        s.remove("connections/xyz/items/" + SAT)
        s.remove("qgis/connections-xyz/Old Bing")
        s.setValue("connections/xyz/items/%s/url" % SAT, "https://tiles.example.test/sat/{z}/{x}/{y}.jpg")
        s.setValue("connections/xyz/items/%s/zmax" % SAT, 20)
        s.setValue("qgis/connections-xyz/Old Bing/url", "https://tiles.example.test/bing/{q}.jpeg")  # QGIS < 3.30
        s.setValue("connections/xyz/items/Hidden/url", "https://tiles.example.test/h/{z}/{x}/{y}.png")
        s.setValue("connections/xyz/items/Hidden/hidden", True)
        self.b = make_layer("building", BUILDINGS, name="buildings")
        self.events = []
        self.im = Imagery()
        self.im.changed.connect(self.events.append)

    def tearDown(self):
        s = QgsSettings()
        for key in ("connections/xyz/items/" + SAT, "connections/xyz/items/Hidden", "qgis/connections-xyz/Old Bing"):
            s.remove(key)
        QgsProject.instance().removeAllMapLayers()

    def imagery_layers(self):
        return [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty(PROPERTY, "")]

    def test_sources_are_esri_then_saved_connections(self):
        names = [n for n, _s in sources()]
        self.assertEqual(names[0], ESRI)
        self.assertIn(SAT, names)
        self.assertIn("Old Bing", names)  # saved by an older QGIS
        self.assertNotIn("Hidden", names)
        self.assertEqual(saved_connections()[SAT]["zmax"], "20")

    def test_no_google_or_bing_address_is_shipped(self):
        import inspect

        import horus_qc.ui.imagery as mod

        src = inspect.getsource(mod).lower()
        for host in ("google.com", "googleapis", "virtualearth", "bing.com", "tiles.virtualearth"):
            self.assertNotIn(host, src)

    def test_one_imagery_layer_under_the_others(self):
        root = QgsProject.instance().layerTreeRoot()
        self.assertTrue(self.im.show(ESRI))
        self.assertEqual(root.children()[-1].layer().customProperty(PROPERTY), ESRI)
        self.assertIn("type=xyz", self.imagery_layers()[0].source())
        self.assertTrue(self.im.show(SAT))  # replaces it, same place
        self.assertEqual([lyr.customProperty(PROPERTY) for lyr in self.imagery_layers()], [SAT])
        self.assertEqual(root.children()[-1].layer().customProperty(PROPERTY), SAT)
        self.assertIn("zmax=20", root.children()[-1].layer().source())
        self.assertEqual(self.im.current(), SAT)
        self.im.off()
        self.assertEqual(self.imagery_layers(), [])
        self.assertEqual(self.events, [ESRI, SAT, ""])
        self.assertEqual(len(QgsProject.instance().mapLayers()), 1)  # the buildings are untouched

    def test_next_cycles_through_the_sources(self):
        names = [n for n, _s in sources()]
        self.im.next()
        self.assertEqual(self.im.current(), names[0])
        self.im.next()
        self.assertEqual(self.im.current(), names[1])
        for _ in range(len(names) - 1):
            self.im.next()
        self.assertEqual(self.im.current(), names[0])

    def test_unknown_source_is_refused(self):
        self.assertFalse(self.im.show("Not saved"))
        self.assertEqual(self.imagery_layers(), [])

    def test_url_is_encoded(self):
        uri = layer_uri({"url": "https://t.example.test/{z}/{x}/{y}.png?key=a&b=c", "zmax": "19"})
        self.assertTrue(uri.startswith("type=xyz&url=https%3A%2F%2F"))
        self.assertIn("%3Fkey%3Da%26b%3Dc", uri)
        self.assertTrue(uri.endswith("&zmax=19"))


if __name__ == "__main__":
    unittest.main()
