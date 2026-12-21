"""Offline tests for the OpenSky data source, projection and X11 client wire protocol."""
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

import aircraft as a


def state(stamp,ident="abcdef",call="ACA123  ",lat=43.75,lon=-79.58,
          alt=3048,speed=102.8888,track=91,ground=False):
    return [ident,call,"Canada",stamp,stamp,lon,lat,alt,ground,speed,track]


class TestAircraft(unittest.TestCase):
    def test_state_vectors(self):
        now=int(time.time())
        data={"time":now,"states":[state(now-3),
            state(now,"123456",None,alt=None,speed=None,track=None,ground=True),
            state(now,"aaaaaa",lat=None),state(now-100,"bbbbbb"),
            state(now,"cccccc",lat=float("nan")),["bad"]]}
        stats={}
        stamp,rows=a.parse_states(data,stats)
        self.assertEqual(stats,dict(raw=6,valid=2,malformed=1,coordinates=2,stale=1))
        self.assertEqual(stamp,now)
        self.assertEqual(rows,[(43.75,-79.58,91,10000,200,0,"ACA123",3),
                              (43.75,-79.58,-1,a.UNKNOWN_ALT,-1,1,"123456",0)])
        self.assertEqual(a.parse_states({"time":now,"states":None}),(now,[]))
        with self.assertRaises(ValueError): a.parse_states([])

    def test_projection(self):
        class Source:
            def snapshot(self,bounds):
                self.bounds=bounds
                return 20,[(43.75,-79.58,0,12000,200,0,"ACA123",3),
                           (43.75,-90,0,0,0,0,"OFFMAP",0)],"OK"
        source=Source()
        self.assertEqual(a.compile_aircraft(source,43.75,-79.58,100000,800,600),
                         b"AIR 1 20 OK\n400 300 0 12000 200 0 ACA123\n")
        self.assertEqual(a.compile_aircraft(source,43.75,-79.58,100000,800,600,predict=True),
                         b"AIR2 1 20 OK\n400 300 0 12000 200 0 3 0 -823 ACA123\n")
        self.assertTrue(source.bounds[0]<43.75<source.bounds[2])
        self.assertTrue(source.bounds[1]<-79.58<source.bounds[3])
        with self.assertRaises(ValueError): a.compile_aircraft(source,100,0,1000,800,600)

    def test_prediction_near_view_edge(self):
        import math
        lat,lon=43.75,-79.58
        scale=100000/math.cos(math.radians(lat))/800
        west=lon+math.degrees(-410*scale/a.R)
        class Source:
            def snapshot(self,bounds):
                return 10,[(lat,west,90,12000,200,0,"INBOUND",0),
                           (lat,lon,90,0,20,1,"GROUND",2)],"OK"
        out=a.compile_aircraft(Source(),lat,lon,100000,800,600,predict=True)
        rows=out.decode().splitlines()
        self.assertEqual(rows[0],"AIR2 2 10 OK")
        self.assertEqual(rows[1],"-10 300 90 12000 200 0 0 823 0 INBOUND")
        self.assertEqual(rows[2],"400 300 90 0 20 1 2 0 0 GROUND")
        self.assertTrue(a.compile_aircraft(Source(),lat,lon,100000,800,600).startswith(b"AIR 1 "))

    def test_background_cache(self):
        source=a.OpenSky(interval=10)
        box=(43,-80,44,-79)
        enter,release=threading.Event(),threading.Event()
        now=int(time.time())
        def fetch(req):
            enter.set()
            if not release.wait(5): raise OSError("test timeout")
            self.assertIn("lamin=",req.full_url)
            return {"time":now,"states":[state(now)]}
        with mock.patch.object(source,"json_request",side_effect=fetch) as get:
            try:
                self.assertEqual(source.snapshot(box)[0],-1)
                self.assertTrue(enter.wait(2))
                self.assertEqual(source.snapshot(box)[0],-1) # no wait on HTTP
                self.assertEqual(get.call_count,1)
            finally: release.set()
            for i in range(100):
                snap=source.snapshot(box)
                if snap[0]>=0: break
                time.sleep(.01)
            self.assertGreaterEqual(snap[0],0)
            self.assertEqual(len(snap[1]),1)
            self.assertEqual(source.snapshot((43.1,-79.9,43.9,-79.1))[1],snap[1])
            self.assertEqual(source.snapshot((0,0,1,1))[0],-1)
            self.assertIn("Zoom in",source.snapshot((0,0,10,10))[2])
            self.assertEqual(get.call_count,1)
            self.assertLessEqual(a.area(source.bounds),25)

    def test_auth_and_retry(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            json.dump({"clientId":"test","clientSecret":"example"},f); f.flush()
            source=a.OpenSky(f.name)
            with mock.patch.object(source,"json_request",return_value={"access_token":"demo-token","expires_in":300}) as get:
                self.assertEqual(source.authorization(),{"Authorization":"Bearer demo-token"})
                self.assertEqual(source.authorization(),{"Authorization":"Bearer demo-token"})
                self.assertEqual(get.call_count,1)
                req=get.call_args[0][0]
                self.assertEqual(req.full_url,a.TOKEN_URL)
                self.assertEqual(urllib.parse.parse_qs(req.data.decode())["client_id"],["test"])
            err=urllib.error.HTTPError(a.STATES_URL,429,"rate limit",
                {"X-Rate-Limit-Retry-After-Seconds":"7200"},None)
            with mock.patch.object(source,"json_request",side_effect=err):
                source.fetch((43,-80,44,-79))
            self.assertGreater(source.next-time.monotonic(),7190)
            self.assertIn("quota",source.status)
            self.assertEqual(a.OpenSky(f.name,5).interval,5)
            with self.assertRaises(ValueError): a.OpenSky(f.name,4)
        self.assertEqual(a.OpenSky(interval=10).interval,10)
        with self.assertRaises(ValueError): a.OpenSky(interval=9)
        with self.assertRaises(ValueError): a.OpenSky(interval=0)

    def test_demo_protocol(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0)); port=s.getsockname()[1]
        proc=subprocess.Popen([sys.executable,"-u","mapserver.py","--demo","--aircraft-demo","--port",str(port)],
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=2): break
                except OSError: time.sleep(.03)
            def req(cmd):
                with socket.create_connection(("127.0.0.1",port),timeout=3) as s:
                    s.sendall(cmd+b"\n")
                    with s.makefile("rb") as f: return f.read()
            base=req(b"MAP 43.75 -79.58 100000 800 600 X11F")
            self.assertTrue(base.startswith(b"OK "))
            air=req(b"AIR 43.75 -79.58 100000 800 600")
            self.assertTrue(air.startswith(b"AIR 8 0 Synthetic data\n"),air)
            self.assertEqual(len(air.splitlines()),9)
            self.assertEqual(base,req(b"MAP 43.75 -79.58 100000 800 600 X11F"))
            self.assertTrue(req(b"AIR 43.75 -79.58 0 800 600").startswith(b"ERR "))
            out=subprocess.check_output(["./mapdump","-p",str(port),"-s","100000","--air-dump"])
            self.assertTrue(out.startswith(b"AIR2 8 0 Synthetic data"),out)
            self.assertTrue(req(b"AIR2 43.75 -79.58 100000 800 600").startswith(b"AIR2 8 0 Synthetic data"))
            subprocess.check_call(["./mapdump","--selftest"])
        finally:
            proc.terminate(); proc.communicate(timeout=5)

    def test_client_rejects_invalid_aircraft(self):
        for reply in (b"AIR2 513 0 OK\n",b"AIR2 1 0 OK\n1000000001 4 0 1000 200 0 0 0 -1000 TEST\n",
                      b"AIR2 1 0 OK\n",b"AIR2 1 -1 Waiting\n",
                      b"AIR2 1 0 OK\n100 100 0 1000 200 0 61 0 -1000 TEST\n"):
            with socket.socket() as server:
                server.bind(("127.0.0.1",0)); server.listen(1); server.settimeout(5)
                proc=subprocess.Popen(["./mapdump","-p",str(server.getsockname()[1]),"--air-dump"],
                                      stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                try:
                    with server.accept()[0] as conn:
                        conn.settimeout(5)
                        with conn.makefile("rb") as f:
                            self.assertTrue(f.readline().startswith(b"AIR2 "))
                        conn.sendall(reply)
                    out,err=proc.communicate(timeout=5)
                    self.assertNotEqual(proc.returncode,0,(out,err))
                finally:
                    if proc.poll() is None:
                        proc.kill(); proc.communicate()

if __name__=="__main__":
    unittest.main(verbosity=2)
