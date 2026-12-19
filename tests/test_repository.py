"""plugins.xml, the plugin repository for installing Horus straight from GitHub, must install in QGIS."""

import configparser
import os
import zipfile
import unittest
import xml.etree.ElementTree as ET  # nosec B405 - the repo's own plugins.xml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def metadata_version():
    with open(os.path.join(ROOT, "horus_qc", "metadata.txt"), encoding="utf-8") as fh:
        return next(line.split("=", 1)[1].strip() for line in fh if line.startswith("version="))


class PluginsXml(unittest.TestCase):
    def setUp(self):
        self.node = ET.parse(os.path.join(ROOT, "plugins.xml")).getroot().find("pyqgis_plugin")  # nosec B314

    def test_qgis_finds_the_right_plugin_folder(self):
        # pyplugin_installer: name = fileName.partition(".")[0]; the ZIP's root folder must have that name
        file_name = self.node.findtext("file_name")
        self.assertEqual(file_name.partition(".")[0], "horus_qc", file_name)
        self.assertEqual(self.node.get("plugin_id"), "horus_qc")

    def test_version_and_download_match_metadata(self):
        v = metadata_version()
        self.assertEqual(self.node.findtext("version"), v)
        self.assertEqual(self.node.get("version"), v)
        meta = configparser.ConfigParser(interpolation=None)
        meta.read(os.path.join(ROOT, "horus_qc", "metadata.txt"), encoding="utf-8")
        beta = meta.getboolean("general", "experimental")
        self.assertEqual(self.node.findtext("experimental"), str(beta))
        if not beta:
            self.assertTrue(self.node.findtext("download_url").endswith("/releases/download/v%s/horus_qc-%s.zip" % (v, v)))
            return
        filename = "horus_qc.%s.zip" % v
        self.assertEqual(self.node.findtext("file_name"), filename)
        self.assertEqual(self.node.findtext("download_url"),
                         "https://raw.githubusercontent.com/AmmarYasser455/horus-qc/beta/packages/" + filename)
        with zipfile.ZipFile(os.path.join(ROOT, "packages", filename)) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                self.assertTrue(name.startswith("horus_qc/"))
                if name.endswith((".py", "metadata.txt")):
                    with open(os.path.join(ROOT, name), "rb") as src:
                        self.assertEqual(archive.read(name), src.read(), name)
