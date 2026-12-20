import io
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path

import mapserver as m
from routing import RoadGraph

class TestRouting(unittest.TestCase):
    def test_directions_and_partial_edges(self):
        g=RoadGraph()
        g.add_way([1,2],{1:(0,0),2:(1000,0)},{"highway":"residential","oneway":"yes","maxspeed":"36"})
        g.finish()
        r=g.route((200,0),(800,0))
        self.assertAlmostEqual(r.distance,600,places=3)
        self.assertAlmostEqual(r.seconds,60,places=3)
        self.assertEqual(r.points,[(200,0),(800,0)])
        with self.assertRaisesRegex(ValueError,"no connected"):
            g.route((800,0),(200,0))
        g=RoadGraph()
        g.add_way([1,2],{1:(0,0),2:(1000,0)},{"highway":"residential","oneway":"-1"})
        self.assertAlmostEqual(g.route((800,0),(200,0)).distance,600,places=3)
        with self.assertRaisesRegex(ValueError,"no connected"):
            g.route((200,0),(800,0))

    def test_topology_and_access(self):
        g=RoadGraph()
        nodes={1:(-100,0),2:(100,0),3:(0,-100),4:(0,100),5:(100,100)}
        g.add_way([1,2],nodes,{"highway":"primary"})
        g.add_way([3,4],nodes,{"highway":"primary"})
        g.add_way([2,5,4],nodes,{"highway":"service","access":"private"})
        with self.assertRaisesRegex(ValueError,"no connected"):
            g.route(nodes[1],nodes[4])
        g.add_way([2,5,4],nodes,{"highway":"service","access":"private","motorcar":"yes"})
        self.assertAlmostEqual(g.route(nodes[1],nodes[4]).distance,400,places=3)
        with self.assertRaisesRegex(ValueError,"within 1 km"):
            g.route((-10000,0),nodes[4])

    def test_fastest_vs_shortest(self):
        g=RoadGraph()
        nodes={1:(0,0),2:(1000,0),3:(500,1000)}
        g.add_way([1,2],nodes,{"highway":"residential","maxspeed":"10"})
        g.add_way([1,3,2],nodes,{"highway":"primary","maxspeed":"100"})
        shortest=g.route(nodes[1],nodes[2],"shortest")
        fastest=g.route(nodes[1],nodes[2],"fastest")
        self.assertLess(shortest.distance,fastest.distance)
        self.assertGreater(shortest.seconds,fastest.seconds)
        self.assertIn(nodes[3],fastest.points)

    def test_import(self):
        data=m.Map(True)
        m.load_xml(io.BytesIO(b"""<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon="0.001"/>
        <node id="3" lat="0" lon="0.002"/><way id="1"><nd ref="1"/><nd ref="99"/><nd ref="2"/><nd ref="3"/>
        <tag k="highway" v="residential"/></way></osm>"""),data)
        self.assertEqual(len(data.graph.segments),1)
        self.assertNotIn(1,data.graph.points)

    def test_protocol(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0)); port=s.getsockname()[1]
        proc=subprocess.Popen([sys.executable,"-u","mapserver.py","--demo","--routing","--port",str(port)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        def req(command):
            with socket.create_connection(("127.0.0.1",port),timeout=5) as s:
                s.sendall((command+"\n").encode())
                with s.makefile("rb") as f:
                    head=f.readline()
                    return head,f.read()
        try:
            for _ in range(100):
                try:
                    req("MAP 43.75 -79.58 6000 800 578 X11F"); break
                except OSError: time.sleep(.03)
            a,b=req("ROUTE fastest 43750000 -79580000 43760000 -79565000")
            self.assertTrue(a.startswith(b"ROUTED "),a)
            rid,dist,secs,lat,lon,span=map(int,a.split()[1:])
            self.assertGreater(dist,1000)
            self.assertGreater(secs,0)
            a,b=req(f"MAP {lat/1e6} {lon/1e6} {span} 800 578 X11F {rid}")
            self.assertTrue(a.startswith(b"OK 4 "),a)
            self.assertIn(b"\x01\x0b",b)
            a,b=req(f"A2MAP2 {lat} {lon} {span} 0 0 0 {rid}")
            self.assertTrue(a.startswith(b"A2OK "),a)
            self.assertIn(b"\x01\x0b",b)
            a,b=req(f"MAP {lat/1e6} {lon/1e6} {span} 800 578 X11F 99999")
            self.assertTrue(a.startswith(b"ERR "),a)
            out=subprocess.check_output(["./mapdump","-p",str(port),"--route","shortest","43.75","-79.58","43.76","-79.565"],text=True)
            rid=int(out.split()[1])
            out=subprocess.check_output(["./mapdump","-p",str(port),"--route-id",str(rid),"--hide","1234567890"],text=True)
            self.assertIn("route",out)
        finally:
            proc.terminate(); proc.communicate(timeout=5)

if __name__=="__main__":
    unittest.main(verbosity=2)
