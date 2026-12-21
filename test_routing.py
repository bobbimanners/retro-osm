import io
import random
import socket
import subprocess
import sys
import time
import unittest
import tempfile
from pathlib import Path

import mapserver as m
from routing import RoadGraph, PackedRoadGraph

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

    def test_turn_restrictions(self):
        nodes={1:(-100,0),2:(0,0),3:(0,100),4:(100,0),5:(100,100)}
        g=RoadGraph()
        for way,refs,name in [(10,[1,2],"From"),(20,[2,3],"Left"),(30,[2,4],"Straight"),(40,[4,5,3],"Detour")]:
            g.add_way(refs,nodes,{"highway":"residential","oneway":"yes","name":name},way)
        members=[("way",10,"from"),("node",2,"via"),("way",20,"to")]
        g.add_restriction({"type":"restriction","restriction":"no_left_turn"},members)
        self.assertEqual(g.finish(),1)
        # Start on the incoming segment, end on the outgoing segment.
        r=g.route((-50,0),nodes[3],"shortest")
        self.assertIn(nodes[5],r.points)
        self.assertNotIn("Left",[step[0] for step in r.steps])
        self.assertAlmostEqual(r.distance,350,places=3)
        self.assertIn("Detour"," ".join(step[0] for step in r.steps))
        # only_straight_on also forbids taking the left edge partway.
        g.no.clear();g.only.clear()
        g.add_restriction({"type":"restriction","restriction":"only_straight_on"},[("way",10,"from"),("node",2,"via"),("way",30,"to")])
        g.finish()
        with self.assertRaisesRegex(ValueError,"no connected"):
            g.route((-50,0),(0,50))
        self.assertAlmostEqual(g.route((-50,0),(50,0)).distance,100,places=3)

    def compare_routes(self,g,p,start,end,mode):
        try:
            r=g.route(start,end,mode)
        except ValueError as err:
            with self.assertRaisesRegex(ValueError,str(err)):
                p.route(start,end,mode)
            return None
        q=p.route(start,end,mode)
        metric="seconds" if mode=="fastest" else "distance"
        self.assertAlmostEqual(getattr(r,metric),getattr(q,metric),places=6)
        # Equal-cost paths can differ in a tie; verify their endpoint and
        # complete directions totals independently.
        self.assertEqual(r.points[0],q.points[0])
        self.assertEqual(r.points[-1],q.points[-1])
        self.assertAlmostEqual(sum(s[1] for s in q.steps),q.distance,places=6)
        self.assertAlmostEqual(sum(s[2] for s in q.steps),q.seconds,places=6)
        return r,q

    def test_packed_long_chain(self):
        g=RoadGraph()
        nodes={i:(i*10,(i%3)*3) for i in range(1001)}
        g.add_way(list(nodes)[:501],nodes,{"highway":"primary","name":"Long Road","maxspeed":"80"},1)
        g.add_way(list(nodes)[500:],nodes,{"highway":"primary","name":"Other Road","maxspeed":"40"},2)
        g.finish()
        p=PackedRoadGraph.from_graph(g)
        self.assertEqual(p.keep.count(1),2)
        for start,end in (((15,2),(9985,2)),((9985,2),(15,2))):
            for mode in ("fastest","shortest"):
                r,q=self.compare_routes(g,p,start,end,mode)
                self.assertEqual(r.points,q.points)
                self.assertEqual([x[0] for x in r.steps],[x[0] for x in q.steps])
                self.assertLess(p.last_visited,10)
                self.assertGreater(g.last_visited,900)
        with self.assertRaisesRegex(ValueError,"cancelled"):
            p.route((15,2),(9985,2),cancelled=lambda:True)

    def test_turn_positions(self):
        g=RoadGraph()
        nodes={1:(0,0),2:(100,0),3:(100,100)}
        g.add_way([1,2],nodes,{"highway":"primary","name":"First"},1)
        g.add_way([2,3],nodes,{"highway":"primary","name":"Second"},2)
        g.finish()
        for graph in (g,PackedRoadGraph.from_graph(g)):
            r=graph.route((25,0),(100,75))
            self.assertEqual(r.turn_points,[(25,0),(100,0),(100,75)])
            self.assertEqual([step[0] for step in r.steps],
                             ["Start on First","Turn left onto Second","Arrive at destination"])
            self.assertAlmostEqual(r.steps[0][1],75,places=4)
            self.assertAlmostEqual(r.steps[1][1],75,places=4)
            self.assertEqual(graph.route((25,0),(75,0)).turn_points,[(25,0),(75,0)])
            self.assertEqual(graph.route((25,0),(25,0)).turn_points,[(25,0)])

    def test_packed_cycles_and_oneway(self):
        g=RoadGraph()
        nodes={1:(0,0),2:(100,0),3:(100,100),4:(0,100)}
        g.add_way([1,2,3,4,1],nodes,{"highway":"residential","oneway":"yes"},1)
        g.finish()
        p=PackedRoadGraph.from_graph(g)
        self.assertEqual(p.keep.count(1),0)
        for start,end in (((20,0),(80,0)),((80,0),(20,0)),((50,0),(50,100))):
            for mode in ("fastest","shortest"):
                r,q=self.compare_routes(g,p,start,end,mode)
                self.assertEqual(r.points,q.points)
        # Broken directional chain: no illegal traversal across it.
        g=RoadGraph()
        g.add_way([1,2],nodes,{"highway":"primary","oneway":"yes"},1)
        g.add_way([3,2],nodes,{"highway":"primary","oneway":"yes"},2)
        g.finish()
        self.compare_routes(g,PackedRoadGraph.from_graph(g),nodes[1],nodes[3],"shortest")

    def test_packed_restricted_uturn(self):
        g=RoadGraph()
        nodes={1:(-100,0),2:(0,0),3:(100,0),4:(0,100),5:(0,200),6:(0,300)}
        for way,refs in ((1,[1,2]),(2,[2,3]),(3,[2,4,5,6])):
            g.add_way(refs,nodes,{"highway":"residential","name":str(way)},way)
        g.add_restriction({"type":"restriction","restriction":"no_straight_on"},
                          [("way",1,"from"),("node",2,"via"),("way",2,"to")])
        g.finish()
        p=PackedRoadGraph.from_graph(g)
        for mode in ("fastest","shortest"):
            r,q=self.compare_routes(g,p,(-50,0),(50,0),mode)
            self.assertEqual(r.points,q.points)
            self.assertIn(nodes[4],q.points)
            self.assertAlmostEqual(q.distance,300,places=3)

    def test_packed_random_routes(self):
        rng=random.Random(182)
        g=RoadGraph()
        nodes={i*8+j:(i*100,j*100) for i in range(8) for j in range(8)}
        way=0
        for u in nodes:
            for v in (u+8,u+1 if u%8!=7 else -1):
                if v not in nodes or rng.random()<.2: continue
                way+=1
                g.add_way([u,v],nodes,{"highway":"residential","oneway":rng.choice(("yes","no","-1")),
                                       "maxspeed":rng.choice(("20","40","60"))},way)
        g.finish()
        p=PackedRoadGraph.from_graph(g)
        for _ in range(100):
            a,b=rng.sample(list(nodes.values()),2)
            for mode in ("fastest","shortest"):
                self.compare_routes(g,p,a,b,mode)

    def test_cache(self):
        osm=b"""<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon="0.001"/>
        <node id="3" lat="0.001" lon="0.001"/><node id="4" lat="0" lon="0.002"/>
        <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/><tag k="oneway" v="yes"/></way>
        <way id="20"><nd ref="2"/><nd ref="3"/><tag k="highway" v="residential"/><tag k="name" v="Left Road"/></way>
        <way id="30"><nd ref="2"/><nd ref="4"/><tag k="highway" v="residential"/></way>
        <relation id="40"><member type="way" ref="10" role="from"/><member type="node" ref="2" role="via"/><member type="way" ref="20" role="to"/>
        <tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation></osm>"""
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"test.osm";cache=Path(d)/"cache.sqlite"
            path.write_bytes(osm)
            a=m.load(str(path),True,cache)
            b=m.load(str(path),True,cache)
            self.assertEqual(list(a.features),list(b.features))
            self.assertEqual(a.graph.no,b.graph.no)
            self.assertEqual(a.graph.offsets,b.graph.offsets)
            self.assertEqual(a.graph.incidence,b.graph.incidence)
            self.assertEqual(a.graph.route(m.project(0,0),m.project(0,.002)),b.graph.route(m.project(0,0),m.project(0,.002)))
            self.assertEqual(list(a.query(-1,-1,100,100)),list(b.query(-1,-1,100,100)))
            b.db.close()
            path.write_bytes(osm+b" ")
            c=m.load(str(path),False,cache)
            self.assertIsNone(c.graph)
            self.assertEqual(list(c.features),list(a.features))

    def test_client_route_wire_coordinates(self):
        cases=[
            (["43.7333636","-79.6011856","49.7662154","-94.4893534"],
             b"ROUTE fastest 43733364 -79601186 49766215 -94489353\n"),
            (["85.05112878","180","-85.05112878","-180"],
             b"ROUTE fastest 85051128 180000000 -85051128 -180000000\n"),
            (["-0.0000006","0.0000006","-0.0000004","0.0000004"],
             b"ROUTE fastest -1 1 0 0\n"),
        ]
        for coords,expected in cases:
            with socket.socket() as server:
                server.bind(("127.0.0.1",0))
                server.listen(1)
                server.settimeout(5)
                proc=subprocess.Popen(["./mapdump","-p",str(server.getsockname()[1]),
                    "--route","fastest"]+coords,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                try:
                    with server.accept()[0] as conn:
                        conn.settimeout(5)
                        with conn.makefile("rb") as f:
                            self.assertEqual(f.readline(),expected)
                        conn.sendall(b"ROUTED 1 1000 60 0 0 750\n")
                    out,err=proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode,0,err)
                    self.assertTrue(out.startswith(b"ROUTED "))
                    self.assertIn(expected,err)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()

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
            head,body=req(f"DIRECTIONS {rid}")
            self.assertTrue(head.startswith(b"STEPS "),head)
            self.assertIn(b"Arrive at destination",body)
            steps=int(head.split()[1])
            head,body=req(f"TURN {rid} 0")
            fields=head.split()
            self.assertEqual(fields[:3],[b"TURN",b"0",str(steps).encode()])
            self.assertTrue(body.startswith(b"Start on"))
            head,body=req(f"TURN {rid} {steps-1}")
            self.assertEqual(body,b"Arrive at destination\n")
            self.assertEqual(int(head.split()[1]),steps-1)
            head,body=req(f"TURN {rid} {steps}")
            self.assertTrue(head.startswith(b"ERR "))
            self.assertIn("Start on",subprocess.check_output(["./mapdump","-p",str(port),"--turn",str(rid),"0"],text=True))
            self.assertIn("Arrive at destination",subprocess.check_output(["./mapdump","-p",str(port),"--directions",str(rid)],text=True))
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
