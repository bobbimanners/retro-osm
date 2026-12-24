"""Scene protocol / polygon topology / DEM regression tests (modern server)."""
import io, math, struct, tempfile, unittest
from pathlib import Path
import mapserver as m
import scenery as s

def decode(payload,span):
    grid,flags=struct.unpack_from("<HH",payload)
    at=4+4*(grid+1)**2
    rows=[]
    while at<len(payload):
        cell,=struct.unpack_from("<H",payload,at);at+=2
        if cell==65535:
            assert at==len(payload)
            return grid,flags,rows
        style,n=struct.unpack_from("<BB",payload,at);at+=2
        coords=[(x*span/65535,y*span/65535) for x,y in struct.iter_unpack("<HH",payload[at:at+n*4])]
        at+=n*4
        assert 0<=cell<2*grid*grid and 3<=n<=255
        rows.append((cell,style,coords))
    raise AssertionError("no terminator")

def poly_area(p):
    return abs(sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(p,p[1:]+p[:1])))/2

class SceneTests(unittest.TestCase):
    def test_water_crossing_and_island(self):
        data=m.Map();span=1000
        # River outer is clipped at both opposite tile edges; island is dry.
        data.add(m.WATER_AREA,"\x011:outer:River",[(-700,-100),(700,-100),(700,100),(-700,100),(-700,-100)])
        data.add(m.WATER_AREA,"\x011:inner:River",[(-100,-50),(100,-50),(100,50),(-100,50),(-100,-50)])
        grid,flags,rows=decode(s.compile_scene(data,0,0,span,16),span)
        self.assertEqual((grid,flags),(16,0))
        water=[p for _,k,p in rows if k==2]
        self.assertAlmostEqual(sum(map(poly_area,water)),180000,delta=150)
        from shapely.geometry import Polygon,Point
        self.assertFalse(any(Polygon(p).covers(Point(500,500)) for p in water))
        self.assertTrue(any(Polygon(p).covers(Point(100,500)) for p in water))
    def test_distance_lod(self):
        span=12000
        data=m.Map()
        # All features run across the tile, including beyond the LOD boundary.
        for kind,y in ((m.PATH,0),(m.PARKING,100),(m.SERVICE,200),
                       (m.LOCAL,300),(m.SECONDARY,400),(m.MAIN,500),
                       (m.MOTORWAY,600),(m.RAIL,700)):
            data.add(kind,"",[(-7000,y),(7000,y)])
        # Closed water remains distant; a far-only service road disappears.
        data.add(m.WATER_AREA,"lake",[(4000,1000),(5000,1000),(5000,2000),
                                      (4000,2000),(4000,1000)])
        data.add(m.SERVICE,"far",[(3500,3000),(4500,3000)])
        old=s.compile_scene(data,0,0,span,32)
        new=s.compile_scene(data,0,0,span,32,lod=True)
        _,_,rows=decode(new,span)
        def max_x(kind):
            return max(x-span/2 for _,k,p in rows if k==kind for x,y in p)
        self.assertLess(len(new),len(old))
        self.assertLess(max_x(m.PATH),900)
        self.assertLess(max_x(m.SERVICE),1100)
        self.assertGreater(max_x(m.SERVICE),650) # retained movement margin
        self.assertLess(max_x(m.LOCAL),2100)
        self.assertGreater(max_x(m.SECONDARY),3500)
        self.assertGreater(max_x(m.MOTORWAY),5999)
        self.assertGreater(max_x(m.WATER),4999)
        # Full detail remains wire-compatible and retains the far service road.
        _,_,rows=decode(old,span)
        self.assertGreater(max_x(m.SERVICE),5999)

    def test_adaptive_mesh_topology(self):
        from collections import Counter
        for span,quality in ((12000,32),(50000,64),(100000,32),(200000,112)):
            units,points,tri=s.adaptive_mesh(span,quality)
            edges=Counter();area=0;near=[];far=[]
            for i,j,k in tri:
                a,b,c=points[i],points[j],points[k]
                z=(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
                self.assertGreater(z,0);area+=z
                for e in ((i,j),(j,k),(k,i)):edges[tuple(sorted(e))]+=1
                x,y=(sum(p[0] for p in (a,b,c))/3,sum(p[1] for p in (a,b,c))/3)
                d=math.hypot(x-units/2,y-units/2)
                if d<units*.05:near.append(z)
                if d>units*.4:far.append(z)
            self.assertEqual(area,2*units*units)
            self.assertLess(min(near),max(far))
            for (i,j),n in edges.items():
                self.assertIn(n,(1,2))
                if n==1:
                    x,y=points[i];X,Y=points[j]
                    self.assertTrue((x==X and x in (0,units)) or (y==Y and y in (0,units)))

    def test_adaptive_scene_overlay(self):
        from shapely.geometry import Polygon,Point
        data=m.Map()
        data.add(m.MOTORWAY,"", [(-25000,0),(25000,0)])
        data.add(m.WATER_AREA,"lake",[(5000,1000),(10000,1000),(10000,5000),
                                      (5000,5000),(5000,1000)])
        span=50000
        payload=s.compile_scene(data,0,0,span,32,"demo",lod=True,adaptive=True)
        nv,ng,flags=struct.unpack_from("<HHH",payload);self.assertEqual(flags,2)
        vertices=[(x,y,z) for x,y,z in struct.iter_unpack("<HHi",payload[6:6+nv*8])]
        at=6+nv*8
        triangles=[Polygon([vertices[i][:2] for i in ids])
                   for ids in struct.iter_unpack("<HHH",payload[at:at+ng*6])]
        at+=ng*6;styles=set()
        while True:
            cell,=struct.unpack_from("<H",payload,at);at+=2
            if cell==65535:break
            kind,n=struct.unpack_from("<BB",payload,at);at+=2;styles.add(kind)
            ax,ay,bx,by=triangles[cell].bounds
            for x,y in struct.iter_unpack("<HH",payload[at:at+n*4]):
                px=ax+(bx-ax)*x/65535;py=ay+(by-ay)*y/65535
                self.assertLessEqual(triangles[cell].distance(Point(px,py)),(bx+by)/65535)
            at+=n*4
        self.assertEqual(at,len(payload));self.assertEqual(styles,{2,8})

    def test_adaptive_dem(self):
        import numpy as np, rasterio
        from rasterio.transform import from_origin
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"dem.tif"
            values=np.array([[200-r+c*2 for c in range(40)] for r in range(40)],dtype=np.float32)
            with rasterio.open(path,"w",driver="GTiff",width=40,height=40,count=1,dtype="float32",
                               crs="EPSG:3857",transform=from_origin(-2000,2000,100,100)) as dst:
                dst.write(values,1)
            u,pts,_=s.adaptive_mesh(1000,32)
            heights,flag=s.adaptive_elevations(path,0,0,1000,u,pts)
            self.assertEqual(flag,1)
            self.assertGreater(heights[pts.index((u,u))],heights[pts.index((0,0))])
            self.assertAlmostEqual(heights[pts.index((u,u))]-heights[pts.index((0,0))],3000,delta=200)
            with self.assertRaises(ValueError):s.adaptive_elevations(path,0,0,10000,u,pts)

    def test_terrain_orientation(self):
        import numpy as np, rasterio
        from rasterio.transform import from_origin
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"dem.tif"
            # North is higher than south; east also higher than west.
            values=np.array([[200-r+c*2 for c in range(20)] for r in range(20)],dtype=np.float32)
            with rasterio.open(path,"w",driver="GTiff",width=20,height=20,count=1,dtype="float32",
                               crs="EPSG:3857",transform=from_origin(-1000,1000,100,100)) as dst:
                dst.write(values,1)
            z,flags=s.elevations(path,0,0,1000,10)
            self.assertEqual(flags,1);self.assertEqual(len(z),121)
            self.assertGreater(z[-11],z[0]);self.assertGreater(z[10],z[0])
            with self.assertRaises(ValueError):s.elevations(path,0,0,10000,10)
    def test_aeroway_compatibility(self):
        data=m.Map();data.aero=m.Map()
        data.aero.add(m.RUNWAY,"R",[(-200,0),(200,0)])
        data.aero.add(m.TAXIWAY,"T",[(-200,50),(200,50)])
        data.aero.add(m.APRON,"A",[(-100,100),(100,100),(100,200),(-100,100)])
        self.assertEqual(m.compile_map(data,0,0,1000,640,480,"X11F"),b"\0")
        wire=m.compile_map(data,0,0,1000,640,480,"X11A")
        styles=[];i=0
        while wire[i]:
            self.assertEqual(wire[i],1);styles.append(wire[i+1]);i+=3+4*wire[i+2]
        self.assertEqual(set(styles),{12,13,14})
        _,_,rows=decode(s.compile_scene(data,0,0,1000,8,"demo"),1000)
        self.assertEqual({k for _,k,_ in rows},{12,13,14})
    def test_import_aeroway(self):
        xml=b"""<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon=".001"/>
        <way id="7"><nd ref="1"/><nd ref="2"/><tag k="aeroway" v="runway"/></way></osm>"""
        data=m.Map();m.load_xml(io.BytesIO(xml),data,aero_only=True)
        self.assertEqual(data.features[0][0],m.RUNWAY)

    def test_alternate_aeroway_cache_source(self):
        xml=b"""<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon=".001"/>
        <way id="7"><nd ref="1"/><nd ref="2"/><tag k="aeroway" v="runway"/></way></osm>"""
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/"filtered.osm";source.write_bytes(b"<osm/>")
            alternate=Path(tmp)/"aero.osm";alternate.write_bytes(xml)
            cache=Path(tmp)/"base.sqlite"
            base=m.Map()
            key=m.cache_key(source,False)
            m.save_cache(cache,key,base)
            before=cache.read_bytes()
            empty=m.load_aeroways(source,cache)
            self.assertEqual(len(empty.features),0);empty.db.close()
            layer=m.load_aeroways(alternate,cache)
            self.assertEqual(len(layer.features),1);layer.db.close()
            again=m.load_aeroways(alternate,cache)
            self.assertEqual(len(again.features),1);again.db.close()
            self.assertEqual(cache.read_bytes(),before)

if __name__=="__main__": unittest.main(verbosity=2)
