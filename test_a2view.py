"""Run alongside the patched RetroMap server, or on its PYTHONPATH."""
import json
import math
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

import a2view as a
import buildings
import mapserver as m


def decode(data):
    assert len(data)%7==0
    lines=list(struct.iter_unpack("<BHBHB",data))
    for style,x0,y0,x1,y1 in lines:
        assert 1<=style<=5 and 0<=x0<560 and 0<=x1<560 and 0<=y0<184 and 0<=y1<184
    return lines


class Tests(unittest.TestCase):
    def test_line_clip(self):
        r=a.Raster(0,0,0,0,0,100,1)
        p=a.line_clip(r,np.array([[0,0,-5],[0,0,20]],float))
        self.assertAlmostEqual(p[0,2],1)
        self.assertAlmostEqual(p[1,2],20)
        self.assertIsNone(a.line_clip(r,np.array([[0,0,-5],[0,0,-2]],float)))
        # A visible line at constant depth yields a true endpoint pair.
        p=np.array([[-1,0,10],[1,0,10]],float)
        runs=list(a.visible_runs(r,p))
        self.assertEqual(len(runs),1)
        self.assertEqual(runs[0][1],92)
        self.assertEqual(runs[0][3],92)
        self.assertGreater(runs[0][2],runs[0][0])

    def test_occlusion(self):
        # Two overlapping front-on squares at different distances.
        near=a.Face(15,np.array([[-5,10,0],[5,10,0],[5,10,10],[-5,10,10]],float))
        far=a.Face(7,np.array([[-10,20,-5],[10,20,-5],[10,20,15],[-10,20,15]],float))
        r=a.Raster(0,0,5,0,0,100,1)
        r.draw(near);before=r.z.copy()
        r.draw(far)
        self.assertTrue(np.array_equal(before[50:130,120:440],r.z[50:130,120:440]))
        self.assertAlmostEqual(r.z[92,280],.1)
        self.assertEqual(list(a.visible_runs(r,np.array([[-1,0,20],[1,0,20]],float))),[])
        r2=a.Raster(0,0,5,0,0,100,1);r2.draw(far);r2.draw(near)
        self.assertTrue(np.array_equal(r.z,r2.z))
        # A polygon crossing the near plane must be clipped, not projected backwards.
        face=a.Face(7,np.array([[-1,-5,0],[1,-5,0],[1,20,0],[-1,20,0]],float))
        r2.draw(face);self.assertTrue(np.isfinite(r2.z).all())

    def test_server(self):
        lat,lon=43.75,-79.58
        def feature(east,north,height):
            x=lon+east/(111320*math.cos(math.radians(lat)))
            y=lat+north/111320
            ring=[[x,y],[x+.00025,y],[x+.00025,y+.00025],[x,y+.00025],[x,y]]
            return {"type":"Feature","properties":{"building":"yes","height":str(height)},
                    "geometry":{"type":"Polygon","coordinates":[ring]}}
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"buildings.geojson";db=Path(d)/"b.sqlite"
            f.write_text(json.dumps({"type":"FeatureCollection","features":[feature(-50,100,15),feature(30,200,40),feature(100,500,60)]}))
            self.assertEqual(buildings.build_cache(f,db),3)
            data=m.demo();cache=buildings.BuildingCache(db);data.buildings=cache
            # The GIS SQLite connection is created in this same thread.
            with m.Server(("127.0.0.1",0),m.Handler) as server:
                server.map=data;server.dem="demo";server.timeout=3
                def fetch(command):
                    result=[]
                    def client():
                        with socket.create_connection(server.server_address,timeout=15) as s:
                            s.sendall(command)
                            while True:
                                b=s.recv(3072)
                                if not b:break
                                result.append(b)
                    t=threading.Thread(target=client);t.start();server.handle_request();t.join(16)
                    self.assertFalse(t.is_alive())
                    return b"".join(result)
                start=time.monotonic()
                initial=fetch(b"A2VIEW 43750000 -79580000 6000 0 15 150 0 0 1 16 1200\n")
                h,p=initial.split(b"\n",1)
                self.assertEqual(h.split()[0],b"A2VIEWOK")
                self.assertEqual(len(p),int(h.split()[-1]))
                img=decode(p);self.assertGreater(len(img),10)
                s=a.get_scene(server,lat,lon,6000,16,None)
                self.assertEqual(s.nobjects,3)
                second=fetch(b"A2VIEW 43750000 -79580000 6000 0 15 150 0 0 0 16 1200\n")
                self.assertNotEqual(img,decode(second.split(b"\n",1)[1]))
                rotated=fetch(b"A2VIEW 43750000 -79580000 6000 90 15 150 100 0 3 16 1200\n")
                h,p=rotated.split(b"\n",1)
                self.assertGreater(int(h.split()[2]),-79580000)
                self.assertEqual(len(p),int(h.split()[-1]))
                self.assertIs(a.get_scene(server,lat,lon,6000,16,None),s)
                self.assertTrue(fetch(b"A2VIEW 43750000 -79580000 6000 999 15 150 0 0 1 16 1200\n").startswith(b"ERR "))
                # The desktop SCENE command remains unmodified.
                old=fetch(b"SCENEB 43.75 -79.58 6000 16\n")
                self.assertTrue(old.startswith(b"SCENE3 "))
                print("Synthetic TCP scene, toggle, navigation, old protocol: %.2f s"%(time.monotonic()-start))
            cache.db.close()
            a._cache.clear()


if __name__=="__main__":unittest.main()
