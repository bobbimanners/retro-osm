#!/usr/bin/env python3
"""Offline end-to-end test: XML importer -> TCP server -> C display-list decoder."""
import io
import http.server
import json
import threading
import urllib.parse
import os
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import tempfile
import unittest
from unittest import mock
import mapserver as m

HERE=os.path.dirname(os.path.abspath(__file__))
FIXTURE=b"""<osm version="0.6">
<node id="1" lat="43.7500" lon="-79.6500"/>
<node id="2" lat="43.7500" lon="-79.5100"/>
<node id="3" lat="43.7400" lon="-79.5800"/>
<node id="4" lat="43.7600" lon="-79.5800"/>
<way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="name" v="Test Avenue"/></way>
<way id="11"><nd ref="3"/><nd ref="4"/><tag k="highway" v="residential"/><tag k="name" v="Test Street"/></way>
</osm>"""

def parse(data,w,h):
    i=0
    records=[]
    while i<len(data):
        op=data[i]; i+=1
        if op==0:
            assert i==len(data)
            return records
        if op==1:
            style,n=data[i:i+2]; i+=2
            assert 1<=style<=10 and n>=2
            points=[struct.unpack_from("<HH",data,i+j*4) for j in range(n)]
            i+=4*n
            assert all(0<=x<w and 0<=y<h for x,y in points)
            records.append((style,points))
        elif op==2:
            x,y,n=struct.unpack_from("<HHB",data,i); i+=5
            assert x<w and y<h and n>0 and i+n<=len(data)
            records.append(("text",data[i:i+n]))
            i+=n
        elif op==3:
            x,y,angle,n=struct.unpack_from("<HHBB",data,i); i+=6
            assert x<w and y<h and n>0 and i+n<=len(data)
            records.append(("rotated",angle,data[i:i+n]))
            i+=n
        elif op==4:
            style,x,y,angle,n=struct.unpack_from("<BHHBB",data,i); i+=7
            assert 1<=style<=10 and x<w and y<h and n>0 and i+n<=len(data)
            records.append(("styled",style,angle,data[i:i+n]))
            i+=n
        elif op==5:
            style,x,y,bw,bh=struct.unpack_from("<BHHHB",data,i); i+=8
            n=((bw+7)//8)*bh
            assert 1<=style<=8 and 0<bw<=w-x and 0<bh<=h-y and i+n<=len(data)
            records.append(("bitmap",style,x,y,bw,bh,data[i:i+n]))
            i+=n
        else:
            raise AssertionError("unknown opcode")
    raise AssertionError("missing END")

class TestMap(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(m.clip((-10,10),(100,10),32,32),((0,10),(31,10)))
        self.assertIsNone(m.clip((-10,-10),(-5,100),32,32))
        self.assertEqual(list(m.paths([(0,0),(1,1),(2,2)],32,32)),[[(0,0),(2,2)]])
        self.assertEqual(list(m.paths([(1,1),(3,3),(1,1)],32,32)),[[(1,1),(3,3),(1,1)]])

    def test_import_clip(self):
        data=m.Map()
        m.load_xml(io.BytesIO(FIXTURE),data)
        self.assertEqual(len(data.features),2)
        records=parse(m.compile_map(data,43.75,-79.58,1000,800,578,"X11"),800,578)
        roads=[r for r in records if r[0]==m.MAIN]
        self.assertEqual(len(roads),1)
        self.assertEqual([x for x,y in roads[0][1]],[0,799])
        self.assertTrue(any(r[0]=="text" for r in records))

    def test_rotated_labels(self):
        data=m.Map()
        cx,cy=m.project(43.75,-79.58)
        data.add(m.MAIN,"Diagonal Avenue",[(cx+900,cy-900),(cx-900,cy+900)])
        p=m.compile_map(data,43.75,-79.58,3000,800,578,"X11R")
        records=parse(p,800,578)
        labels=[r for r in records if r[0]=="rotated"]
        self.assertEqual(labels,[("rotated",32,b"Diagonal Ave")])
        legacy=parse(m.compile_map(data,43.75,-79.58,3000,800,578,"X11"),800,578)
        self.assertTrue(any(r[0]=="text" for r in legacy))
        self.assertFalse(any(r[0]=="rotated" for r in legacy))
        subprocess.check_call([os.path.join(HERE,"mapdump"),"--selftest"])

    def test_abbreviated_road_labels(self):
        cases={
            "Finch Avenue West":"Finch Ave W",
            "Royalcrest Road":"Royalcrest Rd",
            "Avenue Road":"Avenue Rd",
            "St. Clair Avenue West":"St. Clair Ave W",
            "Street Road":"Street Rd",
            "North Queen Street":"North Queen St",
            "HIGHWAY 407":"HWY 407",
            "Highway 7A East":"Hwy 7A E",
            "Highway of Heroes":"Highway of Heroes",
            "Finch Ave. West":"Finch Ave. W",
            "Finch Avenue W":"Finch Ave W",
            "Queen Street":"Queen St",
            "QUEEN STREET":"QUEEN ST",
            "Broadway":"Broadway",
            "The West":"The West",
            "Rue Saint-Denis":"Rue Saint-Denis",
        }
        for original,expected in cases.items():
            self.assertEqual(m.abbreviate_road_name(original),expected)
        data=m.Map()
        data.add(m.LOCAL,"Example Crescent",[(-27,0),(27,0)])
        # Shortening this name makes the road eligible for a label.
        rows=parse(m.compile_map(data,0,0,800,800,578,"X11F"),800,578)
        self.assertTrue(any(r[0]=="styled" and r[3]==b"Example Cres" for r in rows))
        self.assertEqual(data.features[0][1],"Example Crescent")

    def test_dense_way_labels(self):
        data=m.Map()
        # Each source segment is far too short to fit the road name.
        for i in range(20):
            x=-400+i*10
            data.add(m.LOCAL,"Fragment Street",[(x,100+i%2),(x+10,100+(i+1)%2)])
        data.add(m.MAIN,"Long Avenue",[(-650,-100),(650,-100)])
        rows=parse(m.compile_map(data,0,0,1400,1400,700,"X11F"),1400,700)
        self.assertEqual(sum(r[0]=="styled" and r[3]==b"Fragment St" for r in rows),1)
        self.assertGreaterEqual(sum(r[0]=="styled" and r[3]==b"Long Ave" for r in rows),2)
        self.assertEqual(sum(r[0]==m.LOCAL for r in rows),20)
        # The existing Apple II bitmap protocol also gains short-fragment labels.
        rows=parse(m.compile_map(data,0,0,1000,560,184,"DHGRR"),560,184)
        self.assertTrue(any(r[0]=="bitmap" and r[1]==m.LOCAL for r in rows))

    def test_dhgr_rotated_and_continuity(self):
        data=m.Map()
        data.add(m.MAIN,"Diagonal", [(-900,700),(900,-700)])
        p=m.compile_map(data,0,0,2200,560,184,"DHGRR")
        rows=parse(p,560,184)
        bitmap=[r for r in rows if r[0]=="bitmap"]
        self.assertTrue(bitmap)
        self.assertGreater(bitmap[0][5],7)
        self.assertTrue(any(bitmap[0][6]))
        # Previously >744 two-point fragments exhaust the legacy budget.
        data=m.Map()
        for i in range(1300):
            x=(i%50)*18-450; y=(i//50)*18-225
            data.add(m.MOTORWAY,"Highway",[(x,y),(x+8,y)])
        legacy=parse(m.compile_map(data,0,0,1200,560,184,"DHGR"),560,184)
        modern=parse(m.compile_map(data,0,0,1200,560,184,"DHGRR"),560,184)
        self.assertLess(sum(r[0]==m.MOTORWAY for r in legacy),1300)
        self.assertEqual(sum(r[0]==m.MOTORWAY for r in modern),1300)
        merged=m.merge_major_roads([(m.MOTORWAY,"A",[(0,0),(1,0)],1),(m.MOTORWAY,"A",[(1,0),(2,0)],1)])
        self.assertEqual(len(merged),1)
        self.assertEqual(merged[0][2],[(0,0),(1,0),(2,0)])

    def test_service_styles(self):
        self.assertEqual(m.style({"highway":"service","service":"parking_aisle"}),m.PARKING)
        self.assertEqual(m.style({"highway":"service","service":"driveway"}),m.SERVICE)
        data=m.demo()
        p=m.compile_map(data,43.75,-79.58,4000,1000,700,"X11F")
        records=parse(p,1000,700)
        self.assertTrue(any(r[0]==m.PARKING for r in records))
        self.assertTrue(any(r[0]==m.SERVICE for r in records))
        self.assertTrue(any(r[0]=="styled" for r in records))
        old=parse(m.compile_map(data,43.75,-79.58,4000,1000,700,"X11R"),1000,700)
        self.assertFalse(any(r[0] in (m.SERVICE,m.PARKING,"styled") for r in old))
        flat=parse(m.compile_map(data,43.75,-79.58,4000,1000,700,"X11FL"),1000,700)
        self.assertTrue(any(r[0]=="styled" for r in flat))
        self.assertTrue(all(r[2]==0 for r in flat if r[0]=="styled"))

    def test_zoom_declutter(self):
        data=m.demo()
        detail=parse(m.compile_map(data,43.75,-79.58,4000,1000,700,"X11F"),1000,700)
        medium=parse(m.compile_map(data,43.75,-79.58,10000,800,578,"X11F"),800,578)
        wide=parse(m.compile_map(data,43.75,-79.58,80000,800,578,"X11F"),800,578)
        regional=parse(m.compile_map(data,43.75,-79.58,300000,800,578,"X11F"),800,578)
        self.assertTrue(any(r[0]==m.PARKING for r in detail))
        self.assertFalse(any(r[0] in (m.PARKING,m.SERVICE,m.PATH) for r in medium))
        self.assertFalse(any(r[0] in (m.WATER,m.RAIL,m.LOCAL,m.PARK) for r in wide))
        self.assertTrue(all(r[0]==m.MOTORWAY for r in regional))
        self.assertIsNone(m.compile_map(data,43.75,-79.58,4000,1000,700,"X11F",lambda: True))

    def test_water_generalization(self):
        self.assertEqual(m.style({"waterway":"ditch"}),m.WATER_DRAIN)
        self.assertEqual(m.style({"waterway":"drain"}),m.WATER_DRAIN)
        self.assertEqual(m.style({"waterway":"stream"}),m.WATER)
        self.assertEqual(m.style({"natural":"water","water":"stream"}),m.WATER)
        self.assertEqual(m.style({"waterway":"river"}),m.WATER_RIVER)
        self.assertEqual(m.style({"natural":"water","water":"lake"}),m.WATER_AREA)
        self.assertEqual(m.style({"waterway":"riverbank"}),m.WATER_AREA)
        self.assertEqual(m.style({"natural":"coastline"}),m.WATER_COAST)
        data=m.Map()
        def rect(x0,y0,x1,y1):
            return [(x0,y0),(x1,y0),(x1,y1),(x0,y1),(x0,y0)]
        data.add(m.WATER_DRAIN,"Drain",[(-800,-100),(800,-100)])
        data.add(m.WATER,"Creek",[(-800,-200),(800,-200)])
        data.add(m.WATER_RIVER,"River",[(-800,0),(800,0)])
        data.add(m.WATER_AREA,"Pond",rect(-20,100,20,140))
        data.add(m.WATER_AREA,"Narrow strip",rect(-800,-304,800,-300))
        data.add(m.WATER_AREA,"Large Lake",rect(-100000,-50000,100000,50000))
        def water_at(mpp,profile="X11F"):
            rows=parse(m.compile_map(data,0,0,mpp*1000,1000,600,profile),1000,600)
            self.assertTrue(all(r[0]==m.WATER for r in rows),rows)
            return rows
        self.assertEqual(len(water_at(2)),5)
        self.assertEqual(len(water_at(12)),1) # only river
        self.assertEqual(len(water_at(70)),0) # lake shore outside view
        self.assertEqual(len(water_at(500)),1) # large lake persists
        self.assertEqual(len(water_at(500,"HGR")),1) # original style ID
        self.assertEqual(m.simplify_screen([(0,0),(1,1),(2,0),(3,0)],1.1),[(0,0),(3,0)])
        self.assertEqual(m.simplify_screen([(0,0),(1,5),(2,0)],0.9),[(0,0),(1,5),(2,0)])

    def test_water_multipolygon_and_partial_shore(self):
        fixture=b"""<osm version="0.6">
        <node id="1" lat="-1" lon="-1"/><node id="2" lat="-1" lon="1"/>
        <node id="3" lat="1" lon="1"/><node id="4" lat="1" lon="-1"/>
        <node id="5" lat="0.01" lon="0.01"/><node id="6" lat="0.01" lon="-0.01"/>
        <node id="7" lat="-0.01" lon="-0.01"/><node id="8" lat="-0.01" lon="0.01"/>
        <node id="9" lat="-1" lon="2"/><node id="10" lat="1" lon="2"/>
        <node id="11" lat="1" lon="3"/><node id="12" lat="-1" lon="3"/>
        <way id="10"><nd ref="1"/><nd ref="2"/></way>
        <way id="11"><nd ref="3"/><nd ref="2"/></way>
        <way id="12"><nd ref="3"/><nd ref="4"/></way>
        <way id="13"><nd ref="1"/><nd ref="4"/></way>
        <way id="14"><nd ref="5"/><nd ref="6"/><nd ref="7"/><nd ref="8"/><nd ref="5"/></way>
        <way id="15"><nd ref="9"/><nd ref="10"/><nd ref="11"/><nd ref="999"/><nd ref="12"/><nd ref="9"/></way>
        <relation id="100"><member type="way" ref="11" role="outer"/><member type="way" ref="10" role="outer"/>
          <member type="way" ref="13" role="outer"/><member type="way" ref="12" role="outer"/><member type="way" ref="14" role="inner"/>
          <tag k="type" v="multipolygon"/><tag k="natural" v="water"/><tag k="name" v="Big Lake"/></relation>
        <relation id="101"><member type="way" ref="15" role="outer"/><member type="way" ref="888" role="outer"/>
          <tag k="type" v="multipolygon"/><tag k="water" v="lake"/><tag k="name" v="Cut Lake"/></relation>
        <relation id="102"><member type="way" ref="15" role="outer"/>
          <tag k="type" v="multipolygon"/><tag k="water" v="stream"/><tag k="name" v="Creek"/></relation>
        </osm>"""
        layer=m.read_water_xml(io.BytesIO(fixture))
        self.assertEqual(len(layer.features),3)
        outer,inner,part=layer.features
        self.assertEqual(outer[0],m.WATER_AREA)
        self.assertEqual(outer[2][0],outer[2][-1])
        self.assertEqual(len(outer[2]),5)
        self.assertGreater(outer[3],1e10)
        self.assertEqual(inner[0],m.WATER_AREA)
        self.assertEqual(part[0],m.WATER_SHORE)
        self.assertNotEqual(part[2][0],part[2][-1])
        self.assertEqual(set(part[2]),{m.project(-1,2),m.project(1,2),m.project(1,3),m.project(-1,3)})
        # No invented connection from either end of the missing way.
        self.assertEqual({part[2][0],part[2][-1]},{m.project(1,3),m.project(-1,3)})
        data=m.Map();data.water=layer
        for profile,w,h in (("X11F",1000,600),("DHGRR",560,184)):
            rows=parse(m.compile_map(data,0,1,1000000,w,h,profile),w,h)
            self.assertGreaterEqual(len(rows),2)
            self.assertTrue(all(r[0]==m.WATER for r in rows))
        # Simulate an existing 0.11 cache: no relation data in the base.
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"sample.osm");cache=os.path.join(d,"old.sqlite")
            with open(path,"wb") as f: f.write(fixture)
            base=m.import_map(path,True)
            m.save_cache(cache,m.cache_key(path,True),base)
            old_stat=os.stat(cache)
            for _ in range(2):
                loaded=m.load(path,True,cache)
                self.assertEqual(len(loaded.water.features),3)
                self.assertEqual(len(list(loaded.query(-1e6,-1e6,1e6,1e6))),3)
                self.assertEqual(m.compile_map(loaded,0,1,1000000,1000,600,"X11F"),
                                 m.compile_map(data,0,1,1000000,1000,600,"X11F"))
                loaded.db.close();loaded.water.db.close()
            self.assertEqual(os.stat(cache).st_mtime_ns,old_stat.st_mtime_ns)
            self.assertTrue(os.path.isfile(cache+".water.sqlite"))

    def test_disk_geometry_equivalence(self):
        data=m.Map()
        for i,k in enumerate(sorted(m.PRIORITY)):
            data.add(k,"Feature "+str(k),[(-3000,i*100),(3000,i*100)])
        for size in (20,200,10000):
            data.add(m.WATER_AREA,"Lake",[(0,0),(size,0),(size,size),(0,size),(0,0)])
            data.add(m.WATER_SHORE,"Shore",[(0,0),(size,size)],(size*size,size))
        data.add(m.MOTORWAY,"Offscreen",[(1e7,1e7),(1e7+100,1e7+100)])
        data.db.commit()
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"cache.sqlite")
            m.save_cache(path,"test",data)
            disk=m.load_cache(path,"test",False)
            try:
                self.assertIsInstance(disk.features,m.CachedFeatures)
                self.assertEqual(list(data.features),list(disk.features))
                self.assertEqual(data.features[-1],disk.features[-1])
                self.assertEqual(list(data.query(-5000,-5000,5000,5000)),
                                 list(disk.query(-5000,-5000,5000,5000)))
                for profile,w,h in (("X11F",800,578),("DHGRR",560,184)):
                    for span in (500,6000,30000,150000,1000000):
                        self.assertEqual(m.compile_map(data,0,0,span,w,h,profile),
                                         m.compile_map(disk,0,0,span,w,h,profile),
                                         (profile,span))
            finally:
                disk.db.close()
        data.db.close()

    def test_class_index_upgrade_and_overview_filters(self):
        data=m.Map()
        for k in m.FEATURE_KINDS:
            data.add(k,str(k),[(0,0),(50,100)])
        # These include water right at cutoff boundaries, long skinny areas,
        # and very long incomplete shoreline runs.
        for i,(area,extent) in enumerate(((160000,1000),(159999,1000),
                (150000,1000),(160000,2000),(1,4000),(160000,800),(0,799))):
            for kind in (m.WATER_AREA,m.WATER_SHORE):
                data.add(kind,f"{kind}-{i}",[(i,0),(i,20)],(area,extent))
        data.db.commit()
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"legacy.sqlite")
            m.save_cache(path,"test",data)
            # Simulate a cache created by 0.15.1.
            with sqlite3.connect(path) as db:
                for kind in m.FEATURE_KINDS:
                    db.execute(f"DROP TABLE bounds_class_{kind}")
                db.execute(f"DROP TABLE {m.CLASS_INDEX_MARKER}")
            # A failed optional migration must roll back and serve with the
            # old index, not invalidate or rebuild source data.
            def abort_build(db):
                db.execute(f"CREATE TABLE {m.CLASS_INDEX_MARKER}(version)")
                raise sqlite3.OperationalError("simulated disk full")
            with mock.patch.object(m,"build_class_index",abort_build):
                disk=m.load_cache(path,"test",False)
                self.assertFalse(disk.features.class_index)
                disk.db.close()
            with sqlite3.connect(path) as db:
                self.assertFalse(m.has_class_index(db))
            disk=m.load_cache(path,"test",False)
            try:
                self.assertTrue(disk.features.class_index)
                self.assertEqual(list(disk.features),list(data.features))
                for scale in (None,1,99.9999999,100,100.0000001,1000):
                    for allowed in ({m.MOTORWAY,m.MAIN},{m.WATER_AREA,m.WATER_SHORE},
                                    {m.WATER_AREA,m.WATER_SHORE,m.MOTORWAY},set()):
                        disk.features.class_index=False
                        old=list(disk.query(-100,-100,100,100,allowed,scale))
                        disk.features.class_index=True
                        new=list(disk.query(-100,-100,100,100,allowed,scale))
                        self.assertCountEqual([repr(row) for row in old],[repr(row) for row in new])
                for kind in m.FEATURE_KINDS:
                    count=disk.db.execute(f"SELECT COUNT(*) FROM bounds_class_{kind}").fetchone()[0]
                    self.assertEqual(count,sum(f[0]==kind for f in data.features))
            finally:
                disk.db.close()
            stamp=os.stat(path).st_mtime_ns
            disk=m.load_cache(path,"test",False)
            disk.db.close()
            self.assertEqual(stamp,os.stat(path).st_mtime_ns)
        data.db.close()

    def test_shore_join_by_id(self):
        self.assertEqual(list(m.stitch_shores([[2,3],[2,1],[4,3],[1,4]])),[[2,3,4,1,2]])
        # Touching unrelated geometry is never joined purely by coordinates.
        self.assertEqual(len(list(m.stitch_shores([[1,2],[3,4]]))),2)

    def test_budget_and_lod(self):
        data=m.demo()
        for profile,w,h in (("X11",800,578),("X11R",800,578),("X11F",800,578),("HGR",280,192),("SHR",320,200)):
            payload=m.compile_map(data,43.75,-79.58,6000,w,h,profile)
            self.assertTrue(parse(payload,w,h))
            if profile=="HGR": self.assertLessEqual(len(payload),8192)
        data=m.Map()
        for i in range(1500):
            y=i*3
            data.add(m.MAIN,"Road "+str(i),[(-1000,y),(1000,y)])
        payload=m.compile_map(data,0,0,10000,280,192,"HGR")
        self.assertLessEqual(len(payload),8192)
        self.assertTrue(parse(payload,280,192))

    def test_nominatim_proxy(self):
        # Local mock: exercises HTTP, caching, ASCII wire protocol and real C client.
        seen=[]
        class Mock(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                params=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                seen.append((time.monotonic(),params,self.headers.get("User-Agent")))
                if self.path.startswith("/reverse?"):
                    body=json.dumps({"display_name":"Test Avenue, Toronto, Canada"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length",str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if params["q"]==["Failure"]:
                    self.send_error(429)
                    return
                result=[] if params["q"]==["Missing"] else [{
                    "lat":"43.75","lon":"-79.58",
                    "display_name":"Test Café, Toronto\nCanada",
                    "boundingbox":["43.7499","43.7501","-79.5802","-79.5798"]
                }]
                body=json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self,*args): pass
        httpd=http.server.HTTPServer(("127.0.0.1",0),Mock)
        thread=threading.Thread(target=httpd.serve_forever,daemon=True)
        thread.start()
        with tempfile.TemporaryDirectory() as tmp:
            cache=os.path.join(tmp,"lookup.sqlite3")
            url="http://127.0.0.1:%d/search"%httpd.server_address[1]
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port=sock.getsockname()[1]
            p=subprocess.Popen([sys.executable,os.path.join(HERE,"mapserver.py"),"--demo","--port",str(port),
                                "--nominatim-url",url,"--nominatim-countries","ca","--search-cache",cache],
                               stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            try:
                for _ in range(100):
                    if p.poll() is not None: self.fail("server stopped: "+p.stdout.read())
                    try:
                        with socket.create_connection(("127.0.0.1",port),timeout=.1): pass
                        break
                    except OSError: time.sleep(.03)
                cmd=[os.path.join(HERE,"mapdump"),"-p",str(port),"--find"]
                result=subprocess.check_output(cmd+["Test Cafe"],text=True)
                self.assertIn("43.75000000 -79.58000000 500 m Test Cafe, Toronto Canada",result)
                self.assertEqual(result,subprocess.check_output(cmd+["test cafe"],text=True))
                # Apple II uses the same cached result, but integer coordinates
                # and a bounded 40-column label.
                with socket.create_connection(("127.0.0.1",port),timeout=2) as sock:
                    sock.sendall(b"A2FIND TEST CAFE\n")
                    with sock.makefile("rb") as f:
                        self.assertEqual(f.readline(),b"FOUND 1\n")
                        self.assertEqual(f.readline(),b"43750000 -79580000 500 Test Cafe, Toronto Canada\n")
                self.assertEqual(len(seen),1)
                self.assertEqual(seen[0][1]["countrycodes"],["ca"])
                self.assertIn("RetroMap/0.18.1",seen[0][2])
                self.assertIn("FOUND 0",subprocess.check_output(cmd+["Missing"],text=True))
                with socket.create_connection(("127.0.0.1",port),timeout=2) as sock:
                    sock.sendall(b"A2FIND Missing\n")
                    with sock.makefile("rb") as f:
                        self.assertEqual(f.readline(),b"FOUND 0\n")
                self.assertGreaterEqual(seen[1][0]-seen[0][0],1.0)
                failure=subprocess.run(cmd+["Failure"],capture_output=True,text=True)
                self.assertNotEqual(failure.returncode,0)
                self.assertIn("HTTP 429",failure.stderr)
                self.assertEqual(len(seen),3)
                rev=[os.path.join(HERE,"mapdump"),"-p",str(port),"--reverse","43.75","-79.58"]
                address=subprocess.check_output(rev,text=True)
                self.assertIn("Test Avenue, Toronto, Canada",address)
                self.assertEqual(address,subprocess.check_output(rev,text=True))
                self.assertEqual(len(seen),4)
                self.assertGreaterEqual(seen[3][0]-seen[2][0],1.0)
                self.assertEqual(seen[3][1]["lat"],["43.75000"])
                # Cache survives a fresh Geocoder instance without HTTP.
                geo=m.Geocoder(url,cache,countries="ca")
                self.assertEqual(geo.search("Test Cafe")[0][3],"Test Cafe, Toronto Canada")
                self.assertEqual(geo.search("Missing"),[])
                self.assertEqual(geo.reverse(43.75,-79.58),"Test Avenue, Toronto, Canada")
                self.assertEqual(len(seen),4)
                geo.db.close()
            finally:
                p.terminate()
                p.wait(timeout=5)
                p.stdout.close()
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

    def test_map_reply_timeout_and_errors(self):
        def exchange(reply,delay=0,timeout=None):
            with socket.socket() as listener:
                listener.bind(("127.0.0.1",0)); listener.listen(1)
                port=listener.getsockname()[1]
                def serve():
                    with listener.accept()[0] as conn:
                        conn.settimeout(3)
                        with conn.makefile("rb") as f: f.readline()
                        time.sleep(delay)
                        try: conn.sendall(reply)
                        except OSError: pass
                thread=threading.Thread(target=serve,daemon=True)
                thread.start()
                args=[os.path.join(HERE,"mapdump"),"-p",str(port)]
                if timeout is not None: args.extend(("--map-timeout",str(timeout)))
                result=subprocess.run(args,capture_output=True,text=True,timeout=5)
                thread.join(4)
                return result
        result=exchange(b"OK 3 1\n\0",delay=1.3,timeout=1)
        self.assertNotEqual(result.returncode,0)
        self.assertIn("Map reply timed out after 1 s",result.stderr)
        result=exchange(b"OK 3 1\n\0",delay=1.3)
        self.assertEqual(result.returncode,0,result.stderr)
        result=exchange(b"")
        self.assertIn("Server closed connection before complete map reply",result.stderr)
        result=exchange(b"OK 3 2\n\0")
        self.assertIn("Server closed connection before complete map data",result.stderr)
        result=exchange(b"OK 3 4194305\n")
        self.assertIn("Map reply exceeds valid payload size",result.stderr)

    def test_network_and_c_decoder(self):
        with tempfile.TemporaryDirectory() as tmp:
            name=os.path.join(tmp,"fixture.osm")
            with open(name,"wb") as f: f.write(FIXTURE)
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                port=s.getsockname()[1]
            p=subprocess.Popen([sys.executable,os.path.join(HERE,"mapserver.py"),name,"--port",str(port)],
                               stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            try:
                for _ in range(100):
                    if p.poll() is not None: self.fail("server stopped: "+p.stdout.read())
                    try:
                        with socket.create_connection(("127.0.0.1",port),timeout=.1): pass
                        break
                    except OSError: time.sleep(.03)
                for flag in ("--dump","--flat","--hgr"):
                    output=subprocess.check_output([os.path.join(HERE,"mapdump"),"-p",str(port),"-s","1000","--dump",flag],text=True)
                    print(output.strip())
                    self.assertRegex(output,r"\d+ bytes, [1-9]\d* polylines")
                    if flag=="--dump": self.assertRegex(output,r"\([1-9]\d* angle-coded\)")
                disabled=subprocess.run([os.path.join(HERE,"mapdump"),"-p",str(port),"--find","Test"],capture_output=True,text=True)
                self.assertNotEqual(disabled.returncode,0)
                self.assertIn("Search disabled",disabled.stderr)
                original=subprocess.check_output([os.path.join(HERE,"mapdump"),"-p",str(port),"-s","1000"],text=True)
                hidden=subprocess.check_output([os.path.join(HERE,"mapdump"),"-p",str(port),"-s","1000","--hide","57"],text=True)
                self.assertEqual(original.splitlines()[0],hidden.splitlines()[0])
                self.assertIn("Visible: 0/2 polylines, 0/4 vertices, 0/2 labels",hidden)
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"MAP 43.75 -79.58 1000 800 578 X11\n")
                    f=s.makefile("rb")
                    head=f.readline().split()
                    self.assertEqual(head[:2],[b"OK",b"1"])
                    self.assertTrue(parse(f.read(int(head[2])),800,578))
                    f.close()
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"MAP 43.75 -79.58 1000 800 578 X11R\n")
                    f=s.makefile("rb")
                    head=f.readline().split()
                    self.assertEqual(head[:2],[b"OK",b"2"])
                    self.assertTrue(any(r[0]=="rotated" for r in parse(f.read(int(head[2])),800,578)))
                    f.close()
                for dx,dy,zoom in [(0,0,0),(1,1,1),(-1,-1,-1)]:
                    with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                        s.sendall(("A2MAP 43750000 -79580000 1000 %d %d %d\n"%(dx,dy,zoom)).encode())
                        with s.makefile("rb") as f:
                            head=f.readline().split()
                            self.assertEqual(head[0],b"A2OK")
                            a,b,span,n=map(int,head[1:])
                            self.assertEqual(span,{0:1000,1:500,-1:2000}[zoom])
                            self.assertEqual((a>43750000)-(a<43750000),dy)
                            self.assertEqual((b>-79580000)-(b<-79580000),dx)
                            self.assertTrue(0<n<=8192)
                            rows=parse(f.read(n),560,184)
                            self.assertTrue(all(r[0]=="text" or isinstance(r[0],int) and r[0]<=8 for r in rows))
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"A2MAP2 43750000 -79580000 1000 0 0 0\n")
                    with s.makefile("rb") as f:
                        head=f.readline().split()
                        self.assertEqual(head[0],b"A2OK")
                        self.assertTrue(parse(f.read(int(head[-1])),560,184))
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"A2MAP 43750000 -79580000 1000 5 0 0\n")
                    self.assertTrue(s.recv(256).startswith(b"ERR "))
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"MAP nan -79.58 1000 800 578 X11\n")
                    self.assertTrue(s.recv(256).startswith(b"ERR "))
            finally:
                p.terminate()
                p.wait(timeout=5)
                p.stdout.close()

if __name__=="__main__":
    unittest.main(verbosity=2)
