"""Building layer, geometry budget and SCENE3 contract tests."""
import json, math, struct, tempfile, unittest
from pathlib import Path
import buildings as b
import mapserver as m
import scenery as s
from shapely.geometry import Polygon

def decode_objects(payload):
    nv,ng,flags=struct.unpack_from("<HHH",payload)
    at=6+8*nv+6*ng
    while True:
        cell,=struct.unpack_from("<H",payload,at);at+=2
        if cell==65535:break
        _,n=struct.unpack_from("<BB",payload,at);at+=2+4*n
    count,objects=struct.unpack_from("<HH",payload,at);at+=4
    faces=[]
    for i in range(count):
        style,n,dist=struct.unpack_from("<BBH",payload,at);at+=4
        verts=[tuple(v/100 for v in p) for p in struct.iter_unpack("<iii",payload[at:at+12*n])]
        at+=12*n;faces.append((style,dist,verts))
    assert at==len(payload)
    return objects,faces

class BuildingTests(unittest.TestCase):
    def test_height(self):
        self.assertEqual(b.building_height({"height":"123 m","building:levels":"2"}),123)
        self.assertAlmostEqual(b.building_height({"height":"100 ft"}),30.48)
        self.assertAlmostEqual(b.building_height({"building:levels":"4"}),13.8)
        self.assertEqual(b.building_height({"building":"shed"}),3.5)
        self.assertEqual(b.building_height({"height":"nonsense","building":"house"}),7.5)
    def test_courtyard(self):
        p=Polygon([(0,0),(40,0),(40,40),(0,40)],holes=[[(10,10),(10,30),(30,30),(30,10)]])
        faces=b.extrude(p,20,lambda x,y:2+x*.1)
        roofs=[Polygon([(x,y) for x,y,z in v]) for k,v in faces if k==b.ROOF]
        self.assertAlmostEqual(sum(p.area for p in roofs),1200)
        self.assertEqual(sum(1 for k,v in faces if k!=b.ROOF),8)
        self.assertTrue(all(z==26 for k,v in faces if k==b.ROOF for x,y,z in v))
    def test_cache_scene_and_lod(self):
        lat,lon=b.CN_LAT,b.CN_LON
        def feature(dx,dy,h,name):
            x=lon+dx*.0000124;y=lat+dy*.000009
            return {"type":"Feature","properties":{"building":"yes","height":h,"name":name},
                    "geometry":{"type":"Polygon","coordinates":[[[x,y],[x+.0002,y],[x+.0002,y+.00015],[x,y+.00015],[x,y]]]}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"buildings.geojsonseq";db=Path(tmp)/"buildings.sqlite"
            fs=[feature(50,200,8,"house"),feature(50,8000,180,"skyscraper"),
                feature(50,8000,8,"far house"),feature(0,0,553,"CN Tower")]
            path.write_text("".join("\x1e"+json.dumps(f)+"\n" for f in fs))
            self.assertEqual(b.build_cache(path,db),4)
            cache=b.BuildingCache(db);data=m.Map();data.buildings=cache
            try:
                payload=s.compile_scene(data,lat,lon,50000,32,"demo",lod=True,adaptive=True,objects=True)
                count,faces=decode_objects(payload)
                self.assertEqual(count,3) # two ordinary objects plus CN Tower
                self.assertIn(700,{r for _,r,_ in faces})
                self.assertIn(30000,{r for _,r,_ in faces})
                self.assertGreater(max(z for _,_,v in faces for _,_,z in v),553)
                self.assertLessEqual(len(faces),4800)
                self.assertLessEqual(len(payload),s.MAX_BYTES)
                old=s.compile_scene(data,lat,lon,50000,32,"demo",lod=True,adaptive=True)
                self.assertEqual(payload[:len(old)],old)
                with self.assertRaises(ValueError):b.build_cache(path,db)
            finally:cache.db.close()
    def test_face_budget(self):
        ext=b.compile_objects(None,*b.project(b.CN_LON,b.CN_LAT),.72,50000,32,lambda x,y:100,4)
        self.assertEqual(ext,b"\0\0\0\0")
        ext=b.compile_objects(None,*b.project(b.CN_LON,b.CN_LAT),.72,50000,32,lambda x,y:100,100000)
        self.assertEqual(struct.unpack_from("<HH",ext),(131,1))

if __name__=="__main__":unittest.main()
