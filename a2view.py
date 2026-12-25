"""RetroView A2: server-side monochrome perspective line compiler, using SCENE3.

The Apple II receives projected, clipped 2-D lines and draws Bresenham locally.
All lengths and camera controls are bounded. Existing map/scenery protocols
are unchanged. NumPy and Pillow are only required by this optional endpoint.
"""
import math
import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw

WIDTH, HEIGHT = 560, 184
R = 6378137.0
LIMITS = {1:4500,3:450,4:5000,5:1600,6:3500,7:8000,9:650,10:500,13:1800,14:1200}
ORDER = {k:i for i,k in enumerate((1,2,3,4,10,9,5,6,7,8,14,13,12))}
# DHGR pixels are narrow. Horizontal field of view matches the desktop viewer,
# vertical uses the nominal 280x192 physical aspect.
FX = WIDTH/2/math.tan(math.radians(35))
FY = FX/2
TX, TY = WIDTH/2/FX, HEIGHT/2/FY
NEAR = 1.0
BUILDINGS, GRID = 1, 2


def merc(lat,lon):
    return R*math.radians(lon), R*math.asinh(math.tan(math.radians(lat)))


def moved(lat,lon,heading,forward,right):
    a=math.radians(heading)
    x,y=merc(lat,lon)
    k=math.cos(math.radians(lat))
    x+=(forward*math.sin(a)+right*math.cos(a))/k
    y+=(forward*math.cos(a)-right*math.sin(a))/k
    lat=math.degrees(math.atan(math.sinh(y/R)))
    lon=math.degrees(x/R)
    if abs(lat)>85.051128 or abs(lon)>180:
        raise ValueError("camera outside map")
    return round(lat*1e6),round(lon*1e6)


@dataclass
class Face:
    style: int
    points: np.ndarray
    distance: int = 0

    def __post_init__(self):
        self.bounds=(*self.points[:,:2].min(axis=0),*self.points[:,:2].max(axis=0))


def plane_height(p, x, y):
    a,b,c=p
    dx,dy=b[:2]-a[:2]
    ex,ey=c[:2]-a[:2]
    det=dx*ey-dy*ex
    if abs(det)<1e-12:
        raise ValueError("degenerate terrain triangle")
    u=((x-a[0])*ey-(y-a[1])*ex)/det
    v=(dx*(y-a[1])-dy*(x-a[0]))/det
    return a[2]+u*(b[2]-a[2])+v*(c[2]-a[2]),u,v


class Scene:
    def __init__(self,payload,lat,lon,span):
        self.lat,self.lon,self.span=lat,lon,span
        self.cx,self.cy=merc(lat,lon)
        self.scale=math.cos(math.radians(lat))
        nv,nt,self.dem=struct.unpack_from("<HHH",payload)
        self.terrain=[]; self.overlays=[]; self.objects=[]
        vertices=[]
        offset=6
        for _ in range(nv):
            x,y,z=struct.unpack_from("<HHi",payload,offset); offset+=8
            vertices.append((x*span/65535-span/2,y*span/65535-span/2,z/100))
        vertices=np.array(vertices,dtype=float)
        for _ in range(nt):
            ids=struct.unpack_from("<HHH",payload,offset);offset+=6
            self.terrain.append(Face(0,vertices[list(ids)]))
        while True:
            cell,=struct.unpack_from("<H",payload,offset);offset+=2
            if cell==65535:break
            kind,n=struct.unpack_from("<BB",payload,offset);offset+=2
            xy=np.array(struct.unpack_from("<"+"HH"*n,payload,offset)).reshape(n,2)
            offset+=4*n
            tri=self.terrain[cell]
            x0,y0,x1,y1=tri.bounds
            x=x0+xy[:,0]*(x1-x0)/65535
            y=y0+xy[:,1]*(y1-y0)/65535
            z,_,_=plane_height(tri.points,x,y)
            self.overlays.append(Face(kind,np.column_stack((x,y,z+.04)),LIMITS.get(kind,0)))
        self.overlays.sort(key=lambda f: ORDER.get(f.style,0))
        if offset<len(payload):
            count,self.nobjects=struct.unpack_from("<HH",payload,offset);offset+=4
            for _ in range(count):
                kind,n,d=struct.unpack_from("<BBH",payload,offset);offset+=4
                xyz=np.array(struct.unpack_from("<"+"iii"*n,payload,offset),dtype=float).reshape(n,3)/100
                offset+=12*n
                self.objects.append(Face(kind,xyz,d))
        else:self.nobjects=0
        if offset!=len(payload):raise ValueError("bad SCENE3 length")

    def local(self,lat,lon):
        x,y=merc(lat,lon)
        return (x-self.cx)*self.scale,(y-self.cy)*self.scale

    def ground(self,x,y):
        for f in self.terrain:
            a,b,c,d=f.bounds
            if a-1e-6<=x<=c+1e-6 and b-1e-6<=y<=d+1e-6:
                z,u,v=plane_height(f.points,x,y)
                if min(u,v,1-u-v)>=-1e-8:return float(z)
        raise ValueError("camera outside terrain mesh")


# Two most recently used scenery tiles. Rotations, pitch and small movements
# share the same decoded geometry. Do not hold the lock during GIS work.
_lock=threading.Lock()
_cache=OrderedDict()


def get_scene(server,lat,lon,span,quality,cancelled):
    from scenery import compile_scene
    dem=getattr(server,"dem",None)
    with _lock:
        for key,scene in reversed(_cache.items()):
            if key[:3]!=(server.map,dem,quality) or scene.span!=span:continue
            x,y=scene.local(lat,lon)
            if max(abs(x),abs(y))<=min(350,span*.06):
                _cache.move_to_end(key)
                return scene
    payload=compile_scene(server.map,lat,lon,span,quality,dem,cancelled,
                          lod=True,adaptive=True,objects=True)
    if payload is None:return None
    scene=Scene(payload,lat,lon,span)
    with _lock:
        _cache[(server.map,dem,quality,lat,lon,span)]=scene
        while len(_cache)>2:_cache.popitem(last=False)
    return scene


class Raster:
    def __init__(self,x,y,h,heading,pitch,far,flags):
        a=math.radians(heading);b=math.radians(pitch)
        sa,ca=math.sin(a),math.cos(a);sb,cb=math.sin(b),math.cos(b)
        self.origin=np.array((x,y,h))
        self.rot=np.array(((ca,-sa,0),(sa*sb,ca*sb,cb),(sa*cb,ca*cb,-sb)))
        self.far=far
        self.flags=flags
        # Clip in 3-D before perspective division.
        self.planes=np.array(((0,0,1),(0,0,-1),(1,0,TX),(-1,0,TX),(0,1,TY),(0,-1,TY)))
        self.offsets=np.array((-NEAR,far,0,0,0,0))
        self.z=np.zeros((HEIGHT,WIDTH),dtype=np.float64)
    def clip(self,p):
        ds=p@self.planes.T+self.offsets
        if (ds<0).all(axis=0).any():return None
        if (ds>=0).all():return p
        for normal,o in zip(self.planes,self.offsets):
            d=p@normal+o
            if (d>=0).all():continue
            out=[]
            for i,q in enumerate(p):
                j=(i-1)%len(p)
                if (d[i]>=0)!=(d[j]>=0):
                    out.append(p[j]+(q-p[j])*(d[j]/(d[j]-d[i])))
                if d[i]>=0:out.append(q)
            if len(out)<3:return None
            p=np.array(out)
        return p

    def draw(self,face):
        x,y,_=self.origin
        x0,y0,x1,y1=face.bounds
        if face.distance and math.hypot(max(x0-x,0,x-x1),max(y0-y,0,y-y1))>face.distance:return
        p=(face.points-self.origin)@self.rot.T
        # Degenerate and edge-on polygons have no area.
        cross=np.cross(p[1:-1]-p[0],p[2:]-p[0])
        n=cross[np.argmax(np.einsum("ij,ij->i",cross,cross))]
        d=float(n@p[0])
        if abs(d)<1e-9:return
        p=self.clip(p)
        if p is None:return
        sx=WIDTH/2+FX*p[:,0]/p[:,2]
        sy=HEIGHT/2-FY*p[:,1]/p[:,2]
        coords=np.column_stack((sx,sy))
        low=np.maximum(0,np.floor(coords.min(axis=0)).astype(int))
        high=np.minimum((WIDTH-1,HEIGHT-1),np.ceil(coords.max(axis=0)).astype(int))
        l,t=low;r,b=high
        if l>r or t>b:return
        pts=[tuple(v) for v in np.rint(coords-low).astype(int)]
        size=(r-l+1,b-t+1)
        mask=Image.new("L",size)
        ImageDraw.Draw(mask).polygon(pts,fill=255)
        # Inverse z is affine across a planar polygon in perspective.
        inv=(n[0]*(np.arange(l,r+1)[None,:]-WIDTH/2)/FX+
             n[1]*(HEIGHT/2-np.arange(t,b+1)[:,None])/FY+n[2])/d
        sl=np.s_[t:b+1,l:r+1]
        depth=self.z[sl]
        select=(np.asarray(mask)!=0)&(inv>0)&(inv>=depth-1e-10)
        if not select.any():return
        depth[select]=np.maximum(depth[select],inv[select])


def line_clip(raster,p):
    """Clip a 3-D camera-space segment against near/far and frustum planes."""
    d=p@raster.planes.T+raster.offsets
    lo,hi=0.,1.
    for a,b in zip(d[0],d[1]):
        if a<0 and b<0:return None
        if a<0:lo=max(lo,a/(a-b))
        elif b<0:hi=min(hi,a/(a-b))
    if lo>hi:return None
    return p[0]+np.array([lo,hi])[:,None]*(p[1]-p[0])


def visible_runs(raster,p):
    """Server samples depth only; it does not draw the lines sent to the IIe.

    Interpolate reciprocal depth in screen space. A small local tolerance
    accounts for raster rounding at the edge of the owning face.
    """
    q=1/p[:,2]
    xy=np.column_stack((WIDTH/2+FX*p[:,0]*q,HEIGHT/2-FY*p[:,1]*q))
    length=int(math.ceil(max(abs(xy[1]-xy[0]))))
    if length<1:return
    u=np.linspace(0,1,length+1)
    pix=np.rint(xy[0]+u[:,None]*(xy[1]-xy[0])).astype(int)
    pix[:,0]=np.clip(pix[:,0],0,WIDTH-1)
    pix[:,1]=np.clip(pix[:,1],0,HEIGHT-1)
    inv=q[0]+u*(q[1]-q[0])
    tolerance=abs(q[1]-q[0])/length*2+inv*.003+1e-9
    # At a silhouette, neighbouring raster pixels may cover a different
    # surface. One-pixel conservative depth sampling avoids dotted road
    # outlines caused solely by raster rounding.
    depth=getattr(raster,"edge_depth",raster.z)
    ok=inv+tolerance>=depth[pix[:,1],pix[:,0]]
    first=None
    for i,yes in enumerate(ok):
        if yes and first is None:first=i
        if first is not None and (not yes or i==length):
            last=i if yes else i-1
            if last>first:
                x0,y0=pix[first];x1,y1=pix[last]
                if x0!=x1 or y0!=y1:yield tuple(map(int,(x0,y0,x1,y1)))
            first=None


def lines(scene,x,y,alt,heading,pitch,flags,budget,cancelled=None):
    """Depth-buffer hidden-line removal; send real line endpoints, not pixels."""
    ground=scene.ground(x,y)
    raster=Raster(x,y,ground+alt,heading,pitch,scene.span*.35,flags)
    active=(scene.terrain,scene.overlays,scene.objects if flags&BUILDINGS else [])
    for group in active:
        for i,face in enumerate(group):
            if cancelled and i%128==0 and cancelled():return None
            raster.draw(face)
    padded=np.pad(raster.z,1,mode="edge")
    raster.edge_depth=np.minimum.reduce([padded[dy:dy+HEIGHT,dx:dx+WIDTH]
                                        for dy in range(3) for dx in range(3)])
    # Terrain wire grid is optional. Road/land-use polygons and building
    # edges use the same SCENE3 geometry as the desktop. Shared and duplicate
    # screen edges are emitted only once.
    candidates={}
    for group in (scene.overlays,active[2],scene.terrain if flags&GRID else []):
        for i,face in enumerate(group):
            if cancelled and i%128==0 and cancelled():return None
            x0,y0,x1,y1=face.bounds
            if face.distance and math.hypot(max(x0-x,0,x-x1),max(y0-y,0,y-y1))>face.distance:continue
            p=(face.points-raster.origin)@raster.rot.T
            ds=p@raster.planes.T+raster.offsets
            if (ds<0).all(axis=0).any():continue
            k=face.style
            # Existing Apple II map rasterizer styles: dotted, dashed, solid.
            style=3 if k in (0,3) else 1 if k==1 else 2 if k==2 else 4 if k==4 else 5
            priority=0 if k==0 else 1 if k in (1,3,9,10) else 3 if k in (6,7,8,12) or k>=15 else 2
            for j in range(len(p)):
                seg=line_clip(raster,p[[j-1,j]])
                if seg is None:continue
                for line in visible_runs(raster,seg):
                    a,b,c,d=line
                    key=(a,b,c,d) if (a,b)<=(c,d) else (c,d,a,b)
                    length=max(abs(a-c),abs(b-d))
                    if length<2 and priority<3:continue
                    rank=(priority,length)
                    if key not in candidates or rank>candidates[key][0]:
                        candidates[key]=(rank,style)
    # Bound 6502 work and wire size independently of map density.
    chosen=sorted(candidates.items(),key=lambda item:item[1][0],reverse=True)[:budget]
    payload=bytearray()
    # Dotted background first; major roads and buildings later.
    for (x0,y0,x1,y1),(_,style) in reversed(chosen):
        payload.extend(struct.pack("<BHBHB",style,x0,y0,x1,y1))
    return bytes(payload),ground,len(chosen),len(candidates)


def reply(server,line,cancelled=None):
    _,lat,lon,span,heading,pitch,alt,forward,right,flags,quality,budget=line.decode("ascii").split()
    lat,lon,span,heading,pitch,alt,forward,right,flags,quality,budget=map(int,
        (lat,lon,span,heading,pitch,alt,forward,right,flags,quality,budget))
    if not(-85051128<=lat<=85051128 and -180000000<=lon<=180000000 and
           2000<=span<=50000 and 0<=heading<360 and -10<=pitch<=80 and
           5<=alt<=5000 and abs(forward)<=1000 and abs(right)<=1000 and
           0<=flags<=3 and 4<=quality<=48 and 100<=budget<=2400):
        raise ValueError("invalid A2VIEW camera")
    lat,lon=moved(lat/1e6,lon/1e6,heading,forward,right)
    scene=get_scene(server,lat/1e6,lon/1e6,span,quality,cancelled)
    if scene is None:return None
    x,y=scene.local(lat/1e6,lon/1e6)
    result=lines(scene,x,y,alt,heading,pitch,flags,budget,cancelled)
    if result is None:return None
    payload,ground,n,total=result
    return f"A2VIEWOK {lat} {lon} {round(ground)} {scene.dem} {n} {total} {len(payload)}\n".encode("ascii")+payload
