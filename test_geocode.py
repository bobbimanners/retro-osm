"""Offline geocoder regression tests, including the unchanged TCP protocol."""
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

try:
    import shapely
    HAVE_SHAPELY = hasattr(shapely,"make_valid")
except ImportError:
    HAVE_SHAPELY = False
import geocode as g

HERE=Path(__file__).resolve().parent
X,Y=-79.5,43.7


def feat(geom, coords, **tags):
    return {"type":"Feature","geometry":{"type":geom,"coordinates":coords},"properties":tags}


def point(dx,dy,**tags):
    return feat("Point",[X+dx,Y+dy],**tags)


def line(points,ids,**tags):
    return feat("LineString",[[X+x,Y+y] for x,y in points],**{"@way_nodes":ids},**tags)


def box(x1,y1,x2,y2,**tags):
    return feat("Polygon",[[[X+x1,Y+y1],[X+x2,Y+y1],[X+x2,Y+y2],[X+x1,Y+y2],[X+x1,Y+y1]]],**tags)


@unittest.skipUnless(HAVE_SHAPELY,"requires Shapely >= 2")
class OfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.path=Path(cls.tmp.name)/"geo.sqlite"
        src=Path(cls.tmp.name)/"test.geojsonseq"
        items=[
            box(-.01,-.01,.01,.01,name="Test Province",boundary="administrative",admin_level="4"),
            box(-.004,-.004,.004,.004,name="Exampleville",boundary="administrative",admin_level="8"),
            box(.006,-.004,.009,.004,name="Other Town",boundary="administrative",admin_level="8"),
            line([(-.002,0),(0,0),(.002,0)],[1,2,3],highway="residential",name="Sample Street"),
            line([(0,-.002),(0,0),(0,.002)],[4,2,5],highway="secondary",name="Second Avenue"),
            # Identical crossing coordinates, but no shared OSM node.
            line([(.001,-.002),(.001,0),(.001,.002)],[6,7,8],highway="secondary",name="Overpass Road",layer="1"),
            line([(-.0015,.0002),(.0015,.0002)],[10,11],**{"addr:interpolation":"even"}),
            # Explicit mapped numbers run in the reverse order of the road way.
            point(-.0015,.0002,**{"addr:housenumber":"20","addr:street":"Sample Street"}),
            point(.0015,.0002,**{"addr:housenumber":"10","addr:street":"Sample Street"}),
            # Older interpolation endpoints contain the same numbers at the
            # opposite end of the street. Independent points should win.
            point(-.0015,.0002,**{"@type":"node","@id":10,"addr:housenumber":"10",
                                   "addr:street":"Sample Street","source":"Old interpolation data"}),
            point(.0015,.0002,**{"@type":"node","@id":11,"addr:housenumber":"20",
                                  "addr:street":"Sample Street","source":"Old interpolation data"}),
            box(.0014,.0001,.0016,.0003,**{"addr:housenumber":"10","addr:street":"Sample Street","building":"yes"}),
            point(.0017,-.001,**{"addr:housenumber":"12","addr:street":"Second Avenue","name":"Sample Street Cafe","amenity":"cafe"}),
            point(.007,.0002,**{"addr:housenumber":"10","addr:street":"Sample Street"}),
            line([(.0065,0),(.0085,0)],[30,31],highway="residential",name="Sample Street"),
            point(-.001,-.001,name="Café Québécois",amenity="cafe"),
            point(0,.003,name="Exampleville",place="town"),
            point(.003,.003,**{"name":"Test Stadium","leisure":"stadium","name:fr":"Stade Test"}),
        ]
        src.write_text("\n".join(json.dumps(i) for i in items),encoding="utf-8")
        g.build_cache(src,cls.path)
        cls.geo=g.OfflineGeocoder(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.geo.db.close()
        cls.tmp.cleanup()

    def test_address_exact_and_missing(self):
        ten=self.geo.search("10 Sample St, Exampleville")
        twenty=self.geo.search("20 sample street exampleville")
        self.assertEqual(len(ten),2)
        self.assertEqual(len(twenty),2)
        self.assertTrue(ten[1][3].startswith("Interpolation endpoint:"))
        self.assertTrue(twenty[1][3].startswith("Interpolation endpoint:"))
        self.assertIn("12 Second Avenue",self.geo.search("12 Second Av")[0][3])
        self.assertGreater(ten[0][1],twenty[0][1])
        self.assertIn("10 Sample Street",ten[0][3])
        self.assertIn("20 Sample Street",twenty[0][3])
        self.assertIn("Other Town",self.geo.search("10 Sample St Other Town")[0][3])
        self.assertIn("Street only (address not found)",self.geo.search("12 Sample Street")[0][3])
        self.assertIn("Street only (address not found)",self.geo.search("14 Sample St")[0][3])
        self.assertTrue(all("20 Sample Street" not in r[3] for r in self.geo.search("2 Sample St")))

    def test_names_and_context(self):
        self.assertIn("Cafe Quebecois",self.geo.search("cafe quebecois")[0][3])
        self.assertIn("Test Stadium",self.geo.search("stade test")[0][3])
        self.assertIn("Exampleville",self.geo.search("Sample St Exampleville")[0][3])
        self.assertIn("Other Town",self.geo.search("Sample St Other Town")[0][3])
        self.assertIn("Exampleville",self.geo.search("Exampleville")[0][3])
        self.assertEqual(self.geo.search("unmappedxyz"),[])
        self.assertEqual(self.geo.search('""" OR * xyz'),[])

    def test_joint_nodes_not_geometric_crossings(self):
        rows=self.geo.search("Sample St & Second Ave, Exampleville")
        self.assertEqual(len(rows),1)
        self.assertAlmostEqual(rows[0][0],Y,places=6)
        self.assertAlmostEqual(rows[0][1],X,places=6)
        self.assertIn("Sample Street & Second Avenue",rows[0][3])
        self.assertEqual(self.geo.intersection("Sample St & Overpass Rd"),[])

    def test_reverse(self):
        self.assertIn("Near 20 Sample Street",self.geo.reverse(Y+.0002,X-.0015))
        self.assertTrue(self.geo.reverse(Y+.0002,X+.0015).startswith("10 Sample Street"))
        between=self.geo.reverse(Y+.0002,X+.0004)
        self.assertIn("Near Sample Street",between)
        self.assertNotIn("15",between.split(",")[0])
        self.assertEqual(self.geo.reverse(Y+.1,X+.1),"")
        self.assertIn("Test Province",self.geo.reverse(Y+.009,X+.009))

    def test_reject_regional_filtered_source(self):
        source=Path(self.tmp.name)/"map.osm.pbf"
        source.write_bytes(b"filtered extract")
        source.with_name(source.name+".json").write_text(json.dumps({"rule":["tags-filter","w/highway"]}))
        with self.assertRaisesRegex(ValueError,"derived filtered extract"):
            g.build_cache(source,Path(self.tmp.name)/"bad.sqlite")
        self.assertFalse((Path(self.tmp.name)/"bad.sqlite").exists())

    def test_old_schema_abbreviations(self):
        old=Path(self.tmp.name)/"schema1.sqlite"
        with sqlite3.connect(old) as db:
            self.geo.db.backup(db)
            db.execute("PRAGMA user_version=1")
            db.execute("UPDATE feature SET street='second av' WHERE house='12' AND kind='address'")
            db.execute("UPDATE docs SET terms='12 second av' WHERE house='12'")
            db.execute("INSERT INTO lookup(lookup) VALUES('rebuild')")
        geo=g.OfflineGeocoder(old)
        try:
            self.assertIn("12 Second Avenue",geo.search("12 Second Av")[0][3])
            self.assertIn("12 Second Avenue",geo.search("12 Second Avenue")[0][3])
        finally:
            geo.db.close()

    def test_optional_remote_fallback(self):
        from mapserver import LocalFirstGeocoder
        class Remote:
            calls=0
            def search(self, query):
                self.calls+=1
                return [[0,0,500,"Remote result"]]
            def reverse(self, lat, lon):
                self.calls+=1
                return "Remote address"
        remote=Remote()
        combined=LocalFirstGeocoder(self.geo,remote)
        self.assertIn("Street only",combined.search("14 Sample St")[0][3])
        self.assertIn("20 Sample Street",combined.reverse(Y+.0002,X-.0015))
        self.assertEqual(remote.calls,0)
        self.assertEqual(combined.search("unmappedxyz")[0][3],"Remote result")
        self.assertEqual(combined.reverse(Y+.1,X+.1),"Remote address")
        self.assertEqual(remote.calls,2)

    def test_wire(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        proc=subprocess.Popen([sys.executable,str(HERE/"mapserver.py"),"--demo",
                               "--geocode-cache",str(self.path),"--port",str(port)],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
        def exchange(request):
            with socket.create_connection(("127.0.0.1",port),timeout=2) as sock:
                sock.sendall(request)
                with sock.makefile("rb") as f:
                    return f.read().decode("ascii")
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    self.fail(proc.stdout.read())
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=.1): pass
                    break
                except OSError:
                    time.sleep(.03)
            result=exchange(b"FIND 20 Sample St Exampleville\n")
            self.assertTrue(result.startswith("FOUND 2\n"))
            self.assertIn("20 Sample Street",result)
            result=exchange(b"A2FIND 20 SAMPLE ST EXAMPLEVILLE\n")
            self.assertIn("43700200 -79501500 500 20 Sample Street",result)
            result=exchange(b"REVERSE 43.7002 -79.4985\n")
            self.assertTrue(result.startswith("ADDRESS 10 Sample Street"))
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()


if __name__=="__main__":
    unittest.main()
