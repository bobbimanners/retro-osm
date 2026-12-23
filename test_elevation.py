"""Tests for the independent X11 ELEV raster protocol."""
import math
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import elevation as e
import mapserver as m

def decode(reply):
    head,grid=reply.split(b"\n",1)
    proto,nx,ny,base,step,bands,flag=head.decode().split()
    nx,ny,base,step,bands,flag=map(int,(nx,ny,base,step,bands,flag))
    assert proto=="ELEV1" and len(grid)==nx*ny
    return nx,ny,base,step,bands,flag,grid

def decode_shaded(reply):
    head,grid=reply.split(b"\n",1)
    proto,*fields=head.decode().split()
    nx,ny,base,step,bands,flag,levels=map(int,fields)
    assert proto=="ELEV2" and len(grid)==nx*ny and levels==7
    return nx,ny,base,step,bands,flag,levels,grid

class ElevationTests(unittest.TestCase):
    def test_light_direction(self):
        def shade(east,north):
            samples=[100+east*i-north*j for j in range(3) for i in range(3)]
            return e.shade_grid(samples,1,1,10,10,bytes([0]))[0]
        self.assertEqual(shade(0,0),3)
        self.assertGreater(shade(1,0),3)
        self.assertLess(shade(-1,0),3)
        self.assertLess(shade(0,1),3)
        self.assertGreater(shade(0,-1),3)
        nan=float("nan")
        self.assertEqual(e.shade_grid([nan]*4+[100]+[nan]*4,1,1,10,10,bytes([0])),bytes([3]))
        self.assertEqual(e.shade_grid([nan]*9,1,1,10,10,bytes([255])),bytes([255]))
        samples=[100,101,102,nan,101,102,100,101,102]
        self.assertEqual(e.shade_grid(samples,1,1,10,10,bytes([0]))[0],shade(1,0))

    def test_shaded_demo(self):
        args=(43.75,-79.58,6000,800,400,"demo")
        *plain,grid=decode(e.compile_elevation(*args))
        *shaded,levels,grid2=decode_shaded(e.compile_elevation(*args,hillshade=True))
        self.assertEqual(plain,shaded)
        self.assertEqual(grid,bytes(x//levels for x in grid2))
        self.assertGreater(len(set(x%levels for x in grid2)),1)

    def test_quantize(self):
        base,step,bands,grid=e.quantize([-2,3,12,22,float("nan")])
        self.assertEqual((base,step,bands),(-5,5,6))
        self.assertEqual(grid,bytes([0,1,3,5,255]))
        self.assertEqual(e.quantize([53.25]*2),(50,5,1,bytes([0,0])))
        self.assertLessEqual(e.quantize([-12000,12000])[2],12)
        with self.assertRaises(ValueError):e.quantize([float("nan")])

    def test_demo_rectangular_view(self):
        lat,lon,span,w,h=43.75,-79.58,6000,800,400
        nx,ny,base,step,bands,flag,grid=decode(e.compile_elevation(lat,lon,span,w,h,"demo"))
        self.assertEqual((nx,ny,flag),(200,100,2))
        cx,cy=m.project(lat,lon)
        ms=span/math.cos(math.radians(lat))
        x0=cx-ms/2;y1=cy+ms*h/w/2
        for i,j in [(0,0),(nx-1,0),(0,ny-1),(nx-1,ny-1)]:
            z=160+35*math.sin((x0+(i+.5)*ms/nx)/1400)*math.cos((y1-(j+.5)*ms*h/w/ny)/1100)
            self.assertEqual(grid[j*nx+i],math.floor((z-base)/step))
        self.assertEqual(decode(e.compile_elevation(lat,lon,span,4096,4096,"demo"))[:2],(200,200))
        with self.assertRaises(ValueError):e.compile_elevation(lat,lon,span,w,h,None)

    def test_geotiff_orientation_and_partial_coverage(self):
        try:
            import numpy as np
            import rasterio
            from rasterio.transform import from_origin
        except ImportError:
            self.skipTest("rasterio not installed")
        with tempfile.TemporaryDirectory() as tmp:
            path=pathlib.Path(tmp)/"source.tif"
            # north-east corner is highest; grid exactly 2000 x 1000m.
            data=np.array([[100+10*(9-j)+i*5 for i in range(20)] for j in range(10)],dtype=np.float32)
            with rasterio.open(path,"w",driver="GTiff",width=20,height=10,count=1,dtype="float32",
                               crs="EPSG:3857",transform=from_origin(-1000,500,100,100)) as dst:
                dst.write(data,1)
            nx,ny,base,step,bands,flag,grid=decode(e.compile_elevation(0,0,2000,80,40,path))
            self.assertEqual((nx,ny,flag),(20,10,1))
            self.assertGreater(grid[19],grid[0])
            self.assertGreater(grid[0],grid[180])
            self.assertNotIn(255,grid)
            # same height/width ratio, but map extends beyond DEM on all sides.
            *_,grid=decode(e.compile_elevation(0,0,4000,80,40,path))
            self.assertIn(255,grid)
            self.assertTrue(any(i!=255 for i in grid))
            *_,levels,shaded=decode_shaded(e.compile_elevation(0,0,4000,80,40,path,hillshade=True))
            self.assertEqual(grid,bytes(255 if x==255 else x//levels for x in shaded))
            # Resampling the ramp near the coverage boundary can change
            # the quantized gradient slightly but should not invent cliffs.
            self.assertLessEqual(max(x%levels for x in shaded if x!=255)-min(x%levels for x in shaded if x!=255),2)
            with self.assertRaises(ValueError):e.compile_elevation(1,1,1000,80,40,path)

    def test_tcp_and_headless(self):
        here=pathlib.Path(__file__).resolve().parent
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        proc=subprocess.Popen([sys.executable,str(here/"mapserver.py"),"--demo","--demo-terrain","--port",str(port)],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1",port),.1):break
                except OSError:
                    time.sleep(.05)
            else:self.fail("demo server did not start")
            cmd=[str(here/"mapdump"),"-h","127.0.0.1","-p",str(port),"-g","640","480","--elevation"]
            result=subprocess.run(cmd,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("Elevation: 160x120",result.stdout)
            self.assertIn("19200/19200 cells covered",result.stdout)
            self.assertIn("polylines",result.stdout)
            shaded=subprocess.run(cmd[:-1]+["--hillshade"],capture_output=True,text=True,timeout=10)
            self.assertEqual(shaded.returncode,0,shaded.stderr)
            self.assertIn("Hill shade: 7 levels",shaded.stdout)
            self.assertIn("19200/19200 cells covered",shaded.stdout)
            normal=subprocess.run(cmd[:-1],capture_output=True,text=True,timeout=10)
            self.assertEqual(normal.returncode,0,normal.stderr)
            self.assertNotIn("Elevation:",normal.stdout)
        finally:
            proc.terminate();proc.wait(timeout=10)

if __name__=="__main__":unittest.main(verbosity=2)
