"""Optional independent OSM building-footprint cache and SCENE3 compiler.
Run as a CLI to build a cache; map/routing data are not modified.
"""
import argparse
import json
import math
import os
import re
import sqlite3
import struct
import subprocess
import tempfile
from pathlib import Path

R=6378137.0
SCHEMA=1
# Tiny buildings stay local; tall structures build the skyline.
BANDS=((0,30,10000),(30,80,12000),(80,150,20000),(150,1001,40000))
ROOF,LIGHT,MID,DARK,CONCRETE,GLASS,MAST=range(15,22)
CN_LAT,CN_LON=43.64256,-79.38709

def metres(v):
    if v is None:return None
    s=str(v).strip().lower()
    m=re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(m|metres?|meters?|ft|feet|')?",s)
    if not m:return None
    value=float(m[1])*(.3048 if m[2] in ("ft","feet","'") else 1)
    return value if math.isfinite(value) and 0<value<=1000 else None

def building_height(tags):
    h=metres(tags.get("height"))
    if h:return h
    try:
        levels=float(tags.get("building:levels",""))
        if math.isfinite(levels) and 0<levels<300:return min(1000,levels*3.2+1)
    except (TypeError,ValueError):pass
    kind=tags.get("building")
    if kind in ("garage","garages","shed","hut","roof","carport"):return 3.5
    if kind in ("apartments","office","commercial","retail","hotel"):return 13
    if kind in ("warehouse","industrial","hangar"):return 9
    return 7.5

def project(lon,lat):
    return R*math.radians(lon),R*math.asinh(math.tan(math.radians(max(-85.05,min(85.05,lat)))))

def geo_features(path):
    """Stream RS-prefixed GeoJSON sequence (osmium export) or read GeoJSON."""
    path=Path(path)
    if path.suffix.lower() in (".geojson",".json"):
        doc=json.loads(path.read_text(encoding="utf-8"))
        yield from doc.get("features",[doc])
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            line=line.strip().lstrip("\x1e")
            if line:yield json.loads(line)

def osm_features(path,temp_dir=None):
    # Full referenced nodes and multipolygon members; no -R option.
    with tempfile.TemporaryDirectory(prefix="retromap-buildings-",dir=temp_dir) as tmp:
        extract=Path(tmp)/"buildings.osm.pbf"
        subprocess.run(["osmium","tags-filter",str(path),"w/building","r/building","-o",str(extract)],check=True)
        proc=subprocess.Popen(["osmium","export",str(extract),"-f","geojsonseq"],stdout=subprocess.PIPE,text=True,encoding="utf-8")
        try:
            for line in proc.stdout:
                line=line.strip().lstrip("\x1e")
                if line:yield json.loads(line)
        finally:
            proc.stdout.close()
            if proc.wait():raise RuntimeError("osmium export failed")

def polygon_parts(g):
    if g.is_empty:return
    if g.geom_type=="Polygon":yield g
    elif hasattr(g,"geoms"):
        for part in g.geoms:yield from polygon_parts(part)

def build_cache(source,destination,replace=False):
    import shapely as sh
    from shapely.geometry import shape
    import numpy as np
    def proj_arrays(coords):
        return np.column_stack((R*np.radians(coords[:,0]),R*np.arcsinh(np.tan(np.radians(np.clip(coords[:,1],-85.05,85.05))))))
    dest=Path(destination).expanduser().resolve();source=Path(source).expanduser().resolve()
    if dest==source:raise ValueError("Cache must not overwrite source")
    if dest.exists() and not replace:raise ValueError("Cache exists; choose another path or pass --replace")
    fd,tmp=tempfile.mkstemp(prefix=dest.name+".",suffix=".tmp",dir=dest.parent);os.close(fd)
    conn=None;n=0
    try:
        conn=sqlite3.connect(tmp)
        conn.executescript("""PRAGMA journal_mode=DELETE;
        CREATE TABLE building(id INTEGER PRIMARY KEY,height REAL NOT NULL,name TEXT,shape BLOB NOT NULL,cx REAL,cy REAL);
        CREATE VIRTUAL TABLE bounds USING rtree(id,minx,maxx,miny,maxy,minh,maxh);
        PRAGMA user_version=1;""")
        seq=geo_features(source) if source.suffix.lower() in (".geojson",".json",".geojsonseq",".jsonl",".ndjson") else osm_features(source,dest.parent)
        for feature in seq:
            props=feature.get("properties") or {}
            if not props.get("building") or props["building"] in ("no","construction","proposed","demolished","ruins"):continue
            if not feature.get("geometry"):continue
            # Skip building:part in this first version rather than double-stack
            # overlapping volumes. Whole building outlines are sufficient.
            if props.get("building:part") not in (None,"no"):continue
            geom=shape(feature["geometry"])
            if geom.geom_type not in ("Polygon","MultiPolygon"):continue
            geom=sh.make_valid(sh.transform(geom,proj_arrays))
            h=building_height(props)
            name=str(props.get("name",""))[:160]
            for g in polygon_parts(geom):
                if g.area<5:continue
                g=g.simplify(.25,preserve_topology=True)
                if g.is_empty:continue
                a,b,c,d=g.bounds;mid=g.centroid
                n+=1
                conn.execute("INSERT INTO building VALUES(?,?,?,?,?,?)",(n,h,name,sh.to_wkb(g),mid.x,mid.y))
                conn.execute("INSERT INTO bounds VALUES(?,?,?,?,?,?,?)",(n,a,c,b,d,h,h))
                if n%50000==0:conn.commit();print(f"{n:,} footprints",flush=True)
        conn.commit();conn.close();conn=None
        if replace:os.replace(tmp,dest)
        else:os.link(tmp,dest)
        print(f"{n:,} buildings saved to {dest}",flush=True)
    finally:
        if conn:conn.close()
        if os.path.exists(tmp):os.unlink(tmp)
    return n

class BuildingCache:
    def __init__(self,path):
        self.db=sqlite3.connect(Path(path).expanduser().resolve().as_uri()+"?mode=ro",uri=True)
        if self.db.execute("PRAGMA user_version").fetchone()[0]!=SCHEMA:
            self.db.close();raise ValueError("Wrong building-cache format")
        self.db.execute("SELECT id,height,shape FROM building LIMIT 0")
        self.db.execute("PRAGMA cache_size=-8192")
    def candidates(self,cx,cy,scale,half,margin):
        for low,high,dist in BANDS:
            r=min(half,dist+margin)/scale
            rows=self.db.execute("""SELECT b.height,b.name,b.shape,b.cx,b.cy FROM bounds AS q
            CROSS JOIN building AS b ON b.id=q.id
            WHERE q.minx<=? AND q.maxx>=? AND q.miny<=? AND q.maxy>=?
            AND q.maxh>=? AND q.minh<=? AND b.height>=? AND b.height<?
            ORDER BY (b.cx-?)*(b.cx-?)+(b.cy-?)*(b.cy-?) LIMIT 2500""",
            (cx+r,cx-r,cy+r,cy-r,low,high,low,high,cx,cx,cy,cy))
            for h,name,blob,x,y in rows:
                d=math.hypot(x-cx,y-cy)*scale
                if d<=dist+margin:yield h,name,blob,d,dist

def facing(a,b):
    dx=b[0]-a[0];dy=b[1]-a[1]
    v=(dy-dx)/max(1e-9,math.hypot(dx,dy))
    return LIGHT if v>.45 else DARK if v<-.45 else MID

def extrude(g,h,ground):
    """Faces with roof/courtyard holes respected and walls grounded individually."""
    import shapely as sh
    from shapely.geometry.polygon import orient
    g=orient(g,sign=1)
    rings=[list(g.exterior.coords)[:-1]]+[list(r.coords)[:-1] for r in g.interiors]
    bases={p:ground(*p) for ring in rings for p in ring}
    if not bases or any(z is None for z in bases.values()):return []
    roof=max(bases.values())+h
    faces=[]
    for ring in rings:
        for a,b in zip(ring,ring[1:]+ring[:1]):
            if a==b:continue
            faces.append((facing(a,b),[(a[0],a[1],bases[a]),(b[0],b[1],bases[b]),(b[0],b[1],roof),(a[0],a[1],roof)]))
    if not g.interiors and len(rings[0])<=255:
        faces.append((ROOF,[(x,y,roof) for x,y in rings[0]]))
    else:
        for t in polygon_parts(sh.constrained_delaunay_triangles(g)):
            faces.append((ROOF,[(x,y,roof) for x,y in list(orient(t,sign=1).exterior.coords)[:-1]]))
    return faces

def cn_tower(x,y,z):
    """Approximate, stylized low-poly Toronto landmark, not survey geometry."""
    # radius, height, colour for the segment above this ring.
    rings=[(28,0,CONCRETE),(15,35,CONCRETE),(8,300,CONCRETE),
           (10,335,CONCRETE),(32,342,GLASS),(34,351,GLASS),
           (31,365,CONCRETE),(11,374,CONCRETE),(7,440,CONCRETE),
           (13,445,GLASS),(13,450,GLASS),(5,455,MAST),(2.5,515,MAST),(.7,553,MAST)]
    n=10
    pts=[[(x+r*math.cos(2*math.pi*i/n),y+r*math.sin(2*math.pi*i/n),z+h) for i in range(n)] for r,h,_ in rings]
    faces=[]
    for j in range(len(pts)-1):
        for i in range(n):
            k=(i+1)%n;faces.append((rings[j][2],[pts[j][i],pts[j][k],pts[j+1][k],pts[j+1][i]]))
    faces.append((MAST,pts[-1]))
    return faces

def compile_objects(cache,cx,cy,scale,span,quality,ground,byte_budget,cancelled=None):
    """SCENE3 extension after the SCENE2 terminator: count then explicit 3D faces.
    XY signed centimetres relative to tile centre; Z signed absolute cm.
    A face's range is a ground distance in metres, independent of far plane.
    """
    import shapely as sh
    import numpy as np
    center=np.array([cx,cy]);half=span/2;margin=min(span*.06,350)+60
    budget=max(4,min(byte_budget,quality*16000,1200000))
    face_limit=min(12000,quality*150)
    records=bytearray();faces=0;objects=0
    def add(obj,dist):
        nonlocal faces,objects
        encoded=bytearray();count=0
        for kind,verts in obj:
            if not 3<=len(verts)<=255:continue
            if any(abs(x)>half or abs(y)>half or abs(z)>12000 for x,y,z in verts):return False
            encoded.extend(struct.pack("<BBH",kind,len(verts),dist))
            for x,y,z in verts:encoded.extend(struct.pack("<iii",round(x*100),round(y*100),round(z*100)))
            count+=1
        if not count:return False
        if faces+count>face_limit or len(records)+len(encoded)+4>budget:return False
        records.extend(encoded);faces+=count;objects+=1;return True
    tx,ty=project(CN_LON,CN_LAT);tx=(tx-cx)*scale;ty=(ty-cy)*scale
    if math.hypot(tx,ty)<=30000+margin and abs(tx)<half-40 and abs(ty)<half-40:
        z=ground(tx,ty)
        if z is not None:add(cn_tower(tx,ty,z),30000)
    if cache:
        candidates=sorted(cache.candidates(cx,cy,scale,half,margin),key=lambda c: -c[0]/(100+c[3]))
        for i,(h,name,blob,d,dist) in enumerate(candidates):
            if cancelled and i%64==0 and cancelled():return None
            g=sh.transform(sh.from_wkb(blob),lambda coords:(coords-center)*scale)
            # Suppress OSM CN Tower footprint so the procedural model stands alone.
            if math.hypot(g.centroid.x-tx,g.centroid.y-ty)<40 and (h>100 or "cn tower" in name.lower()):continue
            if d>1500:g=g.simplify(min(12,d/1800),preserve_topology=True)
            for p in polygon_parts(g):
                if p.area<3:continue
                if not add(extrude(p,h,ground),dist) and faces>=face_limit-8:break
            if faces>=face_limit-8 or len(records)>budget-100:break
    return struct.pack("<HH",faces,objects)+records

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",help="OSM PBF/XML or tagged GeoJSON/GeoJSON sequence")
    p.add_argument("cache",help="Separate building SQLite cache")
    p.add_argument("--replace",action="store_true")
    a=p.parse_args();build_cache(a.source,a.cache,a.replace)
if __name__=="__main__":main()
