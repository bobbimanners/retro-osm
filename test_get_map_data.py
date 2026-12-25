"""Offline regression tests for the regional preparation pipeline."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("get_map_data", str(HERE / "get_map_data"))
spec = importlib.util.spec_from_loader(loader.name, loader)
g = importlib.util.module_from_spec(spec)
loader.exec_module(g)


class RegionTests(unittest.TestCase):
    def test_region_and_tiles(self):
        self.assertEqual(g.region_path("Quebec"), "north-america/canada/quebec")
        self.assertEqual(g.region_path("us/new-york"), "north-america/us/new-york")
        self.assertEqual(g.region_path("europe/france"), "europe/france")
        with self.assertRaises(ValueError):
            g.region_path("../ontario")
        self.assertEqual(g.tile_names((-80, 43, -79, 44), 30),
                         ["Copernicus_DSM_COG_10_N43_00_W080_00_DEM"])
        self.assertEqual(g.tile_names((-0.1, -0.1, 0.1, 0.1), 90),
                         [g.tile_name(y, x, 90) for y in (-1, 0) for x in (-1, 0)])
        w, s, e, n = g.padded_bounds((-80, 43, -79, 44), 125)
        self.assertLess(w, -81)
        self.assertGreater(e, -78)
        self.assertLess(s, 42)
        self.assertGreater(n, 45)

    def test_atomic_stage(self):
        with tempfile.TemporaryDirectory() as d:
            source, dest = Path(d) / "source", Path(d) / "derived"
            source.write_text("old")
            calls = []

            def writer(p):
                calls.append(p)
                p.write_text(source.read_text())
            g.stage(dest, [source], "test", writer)
            g.stage(dest, [source], "test", writer)
            self.assertEqual(len(calls), 1)
            source.write_text("new version")

            def fail(p):
                p.write_text("partial")
                raise RuntimeError("failed")
            with self.assertRaises(RuntimeError):
                g.stage(dest, [source], "test", fail)
            self.assertEqual(dest.read_text(), "old")
            g.stage(dest, [source], "test", writer)
            self.assertEqual(dest.read_text(), "new version")

    @unittest.skipUnless(shutil.which("gdalbuildvrt"), "GDAL CLI not installed")
    def test_local_vrt_seam_and_hole(self):
        try:
            import numpy as np
            import rasterio
        except ImportError:
            self.skipTest("rasterio not installed")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / "tiles" / "glo-30"
            cache.mkdir(parents=True)
            names = [g.tile_name(43, lon, 30) for lon in (-81, -80, -78)]
            (cache / "tileList.txt").write_text("\n".join(names))
            for name, lon, height in zip(names, (-81, -80, -78), (100, 200, 400)):
                with rasterio.open(cache / (name + ".tif"), "w", driver="GTiff",
                                   width=10, height=10, count=1, dtype="float32",
                                   crs="EPSG:4326",
                                   transform=rasterio.transform.from_origin(lon,44,.1,.1)) as out:
                    out.write(np.full((10,10), height, dtype="float32"), 1)
            dest = root / "terrain.vrt"
            g.build_dem((-81,43,-77,44), dest, root / "tiles", 30)
            with rasterio.open(dest) as src:
                values = list(src.sample([(-80.1,43.5),(-79.9,43.5),(-78.5,43.5),(-77.5,43.5)],
                                         masked=True))
                self.assertEqual([float(values[i][0]) for i in (0,1,3)], [100,200,400])
                self.assertTrue(values[2].mask[0])
            before = dest.stat().st_mtime_ns
            g.build_dem((-81,43,-77,44), dest, root / "tiles", 30)
            self.assertEqual(dest.stat().st_mtime_ns, before)

    @unittest.skipUnless(shutil.which("osmium"), "osmium CLI not installed")
    def test_pbf_and_all_caches(self):
        try:
            import shapely
            if not hasattr(shapely, "make_valid"):
                self.skipTest("Shapely >= 2 required")
        except ImportError:
            self.skipTest("Shapely not installed")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            xml = root / "sample.osm"
            xml.write_text("""<osm version="0.6" generator="test">
              <bounds minlat="43.7" minlon="-80.1" maxlat="43.8" maxlon="-79.9"/>
              <node id="1" lat="43.75" lon="-80.0"><tag k="addr:housenumber" v="42"/><tag k="addr:street" v="Sample Street"/></node>
              <node id="2" lat="43.751" lon="-80.0"/>
              <node id="3" lat="43.751" lon="-79.999"/>
              <node id="4" lat="43.75" lon="-79.999"/>
              <way id="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/><tag k="name" v="Sample Street"/></way>
              <way id="2"><nd ref="2"/><nd ref="3"/><tag k="aeroway" v="runway"/></way>
              <way id="3"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
                <tag k="building" v="yes"/></way>
              <way id="4"><nd ref="2"/><nd ref="3"/><tag k="highway" v="residential"/><tag k="name" v="Second Avenue"/></way>
            </osm>""")
            source = root / "source.pbf"
            subprocess.run(["osmium","cat",str(xml),"-o",str(source)], check=True)
            self.assertEqual(g.pbf_bounds(source), (-80.1,43.7,-79.9,43.8))
            out = root / "out"
            cmd = [sys.executable, str(HERE / "get_map_data"), "ontario",
                   "--source", str(source), "--output", str(out), "--no-dem"]
            subprocess.run(cmd, check=True)
            files = [out / name for name in ("map.osm.pbf","aero.osm.pbf","map.sqlite",
                                              "map.sqlite.water.sqlite","map.sqlite.aero.sqlite",
                                              "buildings.sqlite")]
            for path in files:
                self.assertTrue(path.is_file(), path)
            with sqlite3.connect(files[-1]) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM building").fetchone()[0], 1)
            from geocode import OfflineGeocoder
            geo = OfflineGeocoder(out / "geocode.sqlite")
            try:
                self.assertIn("42 Sample Street",geo.search("42 Sample St")[0][3])
                self.assertIn("Sample Street & Second Avenue",geo.search("Sample St & Second Ave")[0][3])
            finally:
                geo.db.close()
            files.append(out / "geocode.sqlite")
            before = [p.stat().st_mtime_ns for p in files]
            subprocess.run(cmd, check=True)
            self.assertEqual([p.stat().st_mtime_ns for p in files], before)
            # An existing installation can build only the offline geocoder.
            geo_only = root / "only-geocode"
            subprocess.run([sys.executable,str(HERE / "get_map_data"),"ontario",
                            "--source",str(source),"--output",str(geo_only),
                            "--geocode-only"],check=True)
            self.assertTrue((geo_only / "geocode.sqlite").is_file())
            self.assertFalse((geo_only / "map.sqlite").exists())
            self.assertFalse((geo_only / "terrain.vrt").exists())


if __name__ == "__main__":
    unittest.main()
