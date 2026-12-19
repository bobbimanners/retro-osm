#!/usr/bin/env python3
"""Offline end-to-end test: XML importer -> TCP server -> C display-list decoder."""
import io
import os
import socket
import struct
import subprocess
import sys
import time
import tempfile
import unittest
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
        self.assertEqual(labels,[("rotated",32,b"Diagonal Avenue")])
        legacy=parse(m.compile_map(data,43.75,-79.58,3000,800,578,"X11"),800,578)
        self.assertTrue(any(r[0]=="text" for r in legacy))
        self.assertFalse(any(r[0]=="rotated" for r in legacy))
        subprocess.check_call([os.path.join(HERE,"mapdump"),"--selftest"])

    def test_service_styles(self):
        self.assertEqual(m.style({"highway":"service","service":"parking_aisle"}),m.PARKING)
        self.assertEqual(m.style({"highway":"service","service":"driveway"}),m.SERVICE)
        data=m.demo()
        p=m.compile_map(data,43.75,-79.58,4000,800,578,"X11F")
        records=parse(p,800,578)
        self.assertTrue(any(r[0]==m.PARKING for r in records))
        self.assertTrue(any(r[0]==m.SERVICE for r in records))
        self.assertTrue(any(r[0]=="styled" for r in records))
        old=parse(m.compile_map(data,43.75,-79.58,4000,800,578,"X11R"),800,578)
        self.assertFalse(any(r[0] in (m.SERVICE,m.PARKING,"styled") for r in old))
        flat=parse(m.compile_map(data,43.75,-79.58,4000,800,578,"X11FL"),800,578)
        self.assertTrue(any(r[0]=="styled" for r in flat))
        self.assertTrue(all(r[2]==0 for r in flat if r[0]=="styled"))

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
                original=subprocess.check_output([os.path.join(HERE,"mapdump"),"-p",str(port),"-s","1000"],text=True)
                hidden=subprocess.check_output([os.path.join(HERE,"mapdump"),"-p",str(port),"-s","1000","--hide","57"],text=True)
                self.assertEqual(original.splitlines()[0],hidden.splitlines()[0])
                self.assertIn("Visible: 0/2 polylines, 0/4 vertices, 0/1 labels",hidden)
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
                with socket.create_connection(("127.0.0.1",port),timeout=2) as s:
                    s.sendall(b"MAP nan -79.58 1000 800 578 X11\n")
                    self.assertTrue(s.recv(256).startswith(b"ERR "))
            finally:
                p.terminate()
                p.wait(timeout=5)
                p.stdout.close()

if __name__=="__main__":
    unittest.main(verbosity=2)
