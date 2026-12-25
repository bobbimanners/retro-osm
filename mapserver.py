#!/usr/bin/env python3
"""RetroMap v0.19.2: compile OSM ways into a compact screen-space display list."""
import argparse
from collections import OrderedDict, defaultdict, deque
from array import array
from itertools import chain
from routing import RoadGraph, PackedRoadGraph
import a2font
import aircraft
import hashlib
import json
import os
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.error
import unicodedata
import math
import re
import socketserver
import select
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import tempfile
import xml.etree.ElementTree as ET

R = 6378137.0
MAX_LAT = 85.05112878
END, POLYLINE, TEXT, ROTEXT, STYLED_TEXT = 0, 1, 2, 3, 4
# Style IDs (in draw order). Stroke widths/colors belong to the renderer.
PARK, WATER, PATH, RAIL, LOCAL, SECONDARY, MAIN, MOTORWAY, SERVICE, PARKING = range(1, 11)
# Internal hydrology classes; all map to the existing wire style WATER (2).
WATER_DRAIN, WATER_RIVER, WATER_AREA, WATER_COAST, WATER_SHORE = range(11,16)
RUNWAY, TAXIWAY, APRON = range(16,19)
AERO_KINDS={RUNWAY,TAXIWAY,APRON}
AERO_PROFILES=("X11A","X11AL")
AERO_WIRE={RUNWAY:12,TAXIWAY:13,APRON:14}
WATER_KINDS = {WATER,WATER_DRAIN,WATER_RIVER,WATER_AREA,WATER_COAST,WATER_SHORE}
# Draw and budget priority independent of wire style IDs.
PRIORITY = {k:i for i,k in enumerate((PARK,WATER_DRAIN,WATER,WATER_RIVER,WATER_AREA,WATER_COAST,WATER_SHORE,
                                     PATH,RAIL,PARKING,SERVICE,LOCAL,SECONDARY,MAIN,MOTORWAY,APRON,TAXIWAY,RUNWAY))}
# Max ground metres per pixel for linear water features.
WATER_LIMITS = {WATER_DRAIN:3, WATER:10, WATER_RIVER:60}
FILTER_PROFILES = ("X11F", "X11FL")+AERO_PROFILES
NAMES = ("park", "water", "path", "rail", "local", "secondary", "main", "motorway", "service", "parking")
ROUTE_STYLE = 11 # wire only, not an OSM feature class
MAX_PAYLOAD = 4 * 1024 * 1024


def project(lat, lon):
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    return R * math.radians(lon), R * math.asinh(math.tan(math.radians(lat)))


def style(tags):
    h = tags.get("highway", "")
    if tags.get("area") == "yes" and h:
        return None
    if h in ("motorway", "motorway_link", "trunk", "trunk_link"):
        return MOTORWAY
    if h in ("primary", "primary_link", "secondary", "secondary_link"):
        return MAIN
    if h in ("tertiary", "tertiary_link"):
        return SECONDARY
    if h == "service":
        return PARKING if tags.get("service") == "parking_aisle" else SERVICE
    if h in ("residential", "unclassified", "living_street", "road"):
        return LOCAL
    if h in ("footway", "cycleway", "path", "track", "pedestrian", "steps", "bridleway"):
        return PATH
    if tags.get("railway") in ("rail", "light_rail", "tram", "subway"):
        return RAIL
    waterway=tags.get("waterway","")
    water=tags.get("water","")
    natural=tags.get("natural","")
    if natural=="coastline":
        return WATER_COAST
    # A narrow stream polygon should not evade the stream cutoff.
    if waterway in ("drain","ditch") or water in ("drain","ditch"):
        return WATER_DRAIN
    if waterway=="stream" or water=="stream":
        return WATER
    if natural=="water" or waterway=="riverbank" or tags.get("landuse")=="reservoir":
        return WATER_AREA
    if waterway in ("river","canal"):
        return WATER_RIVER
    if tags.get("leisure") == "park" or tags.get("landuse") in ("forest", "grass", "recreation_ground"):
        return PARK
    return None


# One R-tree per feature class. For lakes/shorelines, a third dimension
# stores the largest projected metres/pixel scale at which they can survive
# overview filtering. Keep the old bounds tree for older server versions.
CLASS_INDEX_MARKER="retromap_class_index_v1"
FEATURE_KINDS=tuple(sorted(PRIORITY))
SCALED_WATER={WATER_AREA,WATER_SHORE}


def has_class_index(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (CLASS_INDEX_MARKER,)).fetchone() is not None


def water_max_scale(kind,area,extent):
    if kind==WATER_AREA:
        return min(math.sqrt(area/16),area/(1.5*extent)) if extent else math.sqrt(area/16)
    return min(extent/8,max(math.sqrt(area/16),extent/40))


def build_class_index(db):
    # Caller owns a transaction. The marker is committed only after all
    # trees are populated; an interrupted upgrade rolls back in its entirety.
    started=last=time.monotonic()
    total=db.execute("SELECT COALESCE(MAX(id)+1,0) FROM cached_features").fetchone()[0]
    print(f"Building feature-class spatial indexes for {total:,} features (one-time)...",flush=True)
    inserts={}
    batches={kind:[] for kind in FEATURE_KINDS}
    for kind in FEATURE_KINDS:
        columns="id,minx,maxx,miny,maxy"
        if kind in SCALED_WATER: columns+=",minscale,maxscale"
        db.execute(f"CREATE VIRTUAL TABLE bounds_class_{kind} USING rtree({columns})")
        inserts[kind]=f"INSERT INTO bounds_class_{kind} VALUES("+",".join("?" for _ in columns.split(","))+")"
    # Scan feature metadata in ID order, looking up its old spatial bounds.
    # Do not decode/copy geometry; buffer only a few thousand bounds per class.
    rows=db.execute("SELECT f.id,b.minx,b.maxx,b.miny,b.maxy,f.kind,f.area,f.extent "
                    "FROM cached_features AS f CROSS JOIN bounds AS b ON b.id=f.id ORDER BY f.id")
    for count,row in enumerate(rows,1):
        i,x0,x1,y0,y1,kind,area,extent=row
        record=(i,x0,x1,y0,y1)
        if kind in SCALED_WATER:
            scale=water_max_scale(kind,area,extent)
            record+=(scale,scale)
        batch=batches[kind]
        batch.append(record)
        if len(batch)>=4096:
            db.executemany(inserts[kind],batch)
            batch.clear()
        if count%16384==0 and time.monotonic()-last>=2:
            last=time.monotonic()
            print(f"  Indexed {count:,}/{total:,} features ({last-started:.0f}s)",flush=True)
    for kind,batch in batches.items():
        if batch: db.executemany(inserts[kind],batch)
    db.execute(f"CREATE TABLE {CLASS_INDEX_MARKER}(version INTEGER)")
    print(f"Feature-class indexes built ({time.monotonic()-started:.1f}s)",flush=True)


def upgrade_class_index(path,key):
    # Existing caches are upgraded in place, transactionally. A read-only
    # cache or insufficient disk space is not a reason to stop serving maps.
    try:
        db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=rw",uri=True)
        try:
            db.execute("PRAGMA cache_size=-32768")
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT key FROM retromap_cache").fetchone()
            if row and row[0]==key and not has_class_index(db):
                build_class_index(db)
            db.commit()
        finally:
            db.close()
    except sqlite3.Error as e:
        print(f"Could not upgrade feature-class index: {e}; using original spatial index",flush=True)


class CachedFeatures:
    """Read-only view of the feature table, not a second copy in Python RAM."""
    columns = "kind,name,shape,area,extent"

    def __init__(self, db):
        self.db = db
        self.class_index=has_class_index(db)
        # Cache IDs are contiguous, starting at zero; MAX uses the primary key.
        self.count = db.execute("SELECT COALESCE(MAX(id)+1,0) FROM cached_features").fetchone()[0]

    def __len__(self):
        return self.count

    @staticmethod
    def decode(row):
        kind,name,shape,area,extent = row
        return kind,name,list(struct.iter_unpack("<dd",shape)),area,extent

    def __iter__(self):
        return map(self.decode,self.db.execute(
            "SELECT "+self.columns+" FROM cached_features ORDER BY id"))

    def __getitem__(self, i):
        if i < 0: i += self.count
        if not 0 <= i < self.count: raise IndexError(i)
        row = self.db.execute("SELECT "+self.columns+
                              " FROM cached_features WHERE id=?",(i,)).fetchone()
        if row is None: raise IndexError(i)
        return self.decode(row)

    def query(self, x0, y0, x1, y1, allowed, water_scale):
        if allowed is not None and not allowed: return iter(())
        # The original spatial index is efficient for close-up maps requesting
        # nearly every class. Use disjoint class trees for selective queries.
        if self.class_index and allowed is not None and len(allowed)<10:
            return self.query_classes(x0,y0,x1,y1,allowed,water_scale)
        sql = ("SELECT f.kind,f.name,f.shape,f.area,f.extent FROM bounds AS b "
               "CROSS JOIN cached_features AS f ON f.id=b.id "
               "WHERE b.maxx>=? AND b.minx<=? AND b.maxy>=? AND b.miny<=?")
        args = [x0,x1,y0,y1]
        if allowed is not None:
            sql += " AND f.kind IN ("+",".join("?" for _ in allowed)+")"
            args.extend(sorted(allowed))
        if water_scale is not None:
            sql += self.water_filter()
            args.extend(self.water_args(water_scale))
        return map(self.decode,self.db.execute(sql,args))

    @staticmethod
    def water_filter():
        return (" AND (f.kind!=? OR (f.area>=? AND f.area>=1.5*f.extent*?))"
                " AND (f.kind!=? OR (f.extent>=? AND (f.area>=? OR f.extent>=?)))")

    @staticmethod
    def water_args(scale):
        return (WATER_AREA,16*scale*scale,scale,
                WATER_SHORE,8*scale,16*scale*scale,40*scale)

    def query_classes(self,x0,y0,x1,y1,allowed,water_scale):
        for kind in sorted(allowed & set(FEATURE_KINDS)):
            sql=(f"SELECT f.kind,f.name,f.shape,f.area,f.extent FROM bounds_class_{kind} AS b "
                 "CROSS JOIN cached_features AS f ON f.id=b.id "
                 "WHERE b.maxx>=? AND b.minx<=? AND b.maxy>=? AND b.miny<=?")
            args=[x0,x1,y0,y1]
            if water_scale is not None and kind in SCALED_WATER:
                # The R-tree uses outward-rounded float32 bounds; a small
                # guard handles threshold arithmetic, then test exactly.
                sql+=" AND b.maxscale>=?"+self.water_filter()
                args.append(water_scale*(1-1e-12))
                args.extend(self.water_args(water_scale))
            yield from map(self.decode,self.db.execute(sql,args))


class Map:
    def __init__(self, routing=False, db=None, existing=False):
        self.db = db if db is not None else sqlite3.connect(":memory:")
        self.graph = RoadGraph(self.db,existing) if routing else None
        self.routes = OrderedDict()
        self.next_route = 1
        if not existing: self.db.execute("CREATE VIRTUAL TABLE bounds USING rtree(id,minx,maxx,miny,maxy)")
        self.features = []
        self.water = None
        self.aero = None

    def add(self, kind, name, points, overview=None):
        if len(points) < 2:
            return
        xs, ys = zip(*points)
        i = len(self.features)
        area=extent=0.0
        if kind==WATER_AREA and len(points)>=4 and points[0]==points[-1]:
            # Shift the origin for numerical stability (Web Mercator metres).
            ox,oy=points[0]
            area=abs(sum((a[0]-ox)*(b[1]-oy)-(a[1]-oy)*(b[0]-ox)
                         for a,b in zip(points,points[1:])))*0.5
            extent=max(max(xs)-min(xs),max(ys)-min(ys))
        if overview is not None: area,extent=overview
        self.features.append((kind, name, points, area, extent))
        self.db.execute("INSERT INTO bounds VALUES(?,?,?,?,?)", (i,min(xs),max(xs),min(ys),max(ys)))

    def query(self, x0, y0, x1, y1, allowed=None, water_scale=None):
        if isinstance(self.features,CachedFeatures):
            features=self.features.query(x0,y0,x1,y1,allowed,water_scale)
        else:
            rows = self.db.execute(
                "SELECT id FROM bounds WHERE maxx>=? AND minx<=? AND maxy>=? AND miny<=?",
                (x0,x1,y0,y1))
            features=(self.features[i] for (i,) in rows)
        return chain(features,self.water.query(x0,y0,x1,y1,allowed,water_scale)) if self.water is not None else features


def aeroway_style(tags):
    return {"runway":RUNWAY,"taxiway":TAXIWAY,"apron":APRON,"helipad":APRON}.get(tags.get("aeroway"))

def load_xml(stream, data, aero_only=False):
    nodes = {}
    missing = 0
    started = last = time.monotonic()
    ways = objects = 0
    print("Importing nodes and ways...", flush=True)
    events = ET.iterparse(stream, events=("start", "end"))
    event, root = next(events)
    depth = 1
    for event, elem in events:
        if event == "start":
            depth += 1
            continue
        if depth == 2:
            objects += 1
            if objects % 8192 == 0 and time.monotonic()-last >= 2:
                last=time.monotonic()
                print(f"  {len(nodes):,} nodes, {ways:,} ways, {len(data.features):,} features"+(f", {len(data.graph.segments):,} road segments" if data.graph else "")+f" ({last-started:.0f}s)", flush=True)
            if elem.tag == "node":
                nodes[int(elem.attrib["id"])] = project(float(elem.attrib["lat"]), float(elem.attrib["lon"]))
            elif elem.tag == "way":
                ways += 1
                tags = {t.attrib["k"]: t.attrib["v"] for t in elem.findall("tag")}
                kind = aeroway_style(tags) if aero_only else style(tags)
                if kind is not None or data.graph:
                    refs = [int(n.attrib["ref"]) for n in elem.findall("nd")]
                if data.graph:
                    data.graph.add_way(refs,nodes,tags,int(elem.attrib["id"]))
                if kind is not None:
                    # Break at absent nodes rather than joining unrelated segments.
                    points = []
                    for ref in refs:
                        p = nodes.get(ref)
                        if p is None:
                            missing += 1
                            data.add(kind, tags.get("name", ""), points)
                            points = []
                        else:
                            points.append(p)
                    data.add(kind, tags.get("name", ""), points)
            elif elem.tag=="relation" and data.graph:
                tags={t.attrib["k"]:t.attrib["v"] for t in elem.findall("tag")}
                if tags.get("type")=="restriction":
                    data.graph.add_restriction(tags,[(n.attrib["type"],int(n.attrib["ref"]),n.attrib["role"]) for n in elem.findall("member")])
            root.clear()
        depth -= 1
    data.db.commit()
    if data.graph:
        applied=data.graph.finish()
        print(f"Turn restrictions: {applied:,} incoming-arc rules; {data.graph.unsupported:,} unsupported relations",flush=True)
        print(f"Routing graph: {len(data.graph.points):,} vertices, {len(data.graph.segments):,} segments",flush=True)
    print("Loaded {:,} nodes, {:,} features; {:,} missing references".format(len(nodes),len(data.features),missing), flush=True)
    if missing:
        print("Warning: incomplete or non-node-first OSM input; some ways omitted.", file=sys.stderr)


def stitch_shores(parts):
    """Join only matching OSM node IDs; leave gaps and ambiguous junctions open."""
    endpoints=defaultdict(set)
    pending={}
    for refs in parts:
        if len(refs)<2: continue
        if refs[0]==refs[-1]:
            yield refs; continue
        i=len(pending); pending[i]=refs
        endpoints[refs[0]].add(i); endpoints[refs[-1]].add(i)
    def take(i):
        refs=pending.pop(i)
        endpoints[refs[0]].remove(i); endpoints[refs[-1]].remove(i)
        return refs
    while pending:
        run=deque(take(next(iter(pending))))
        for at_start in (False,True):
            while run[0]!=run[-1]:
                node=run[0] if at_start else run[-1]
                choices=endpoints[node]
                if len(choices)!=1: break
                refs=take(next(iter(choices)))
                if at_start:
                    if refs[-1]!=node: refs=refs[::-1]
                    run.extendleft(reversed(refs[:-1]))
                else:
                    if refs[0]!=node: refs=refs[::-1]
                    run.extend(refs[1:])
        yield list(run)

def shore_parts(refs,nodes):
    run=[]
    for n in refs:
        if n in nodes:
            run.append(n)
        else:
            if len(run)>1: yield run
            run=[]
    if len(run)>1: yield run

def geometry_bounds(parts):
    x0=y0=math.inf
    x1=y1=-math.inf
    for pts in parts:
        for x,y in pts:
            x0=min(x0,x); x1=max(x1,x); y0=min(y0,y); y1=max(y1,y)
    if x0==math.inf: return 0.,0.
    # Bounding box proxy ONLY for incomplete shorelines; not a polygon area.
    return (x1-x0)*(y1-y0),max(x1-x0,y1-y0)

def water_relation(tags):
    if tags.get("type") not in ("multipolygon","boundary"): return False
    if tags.get("water") in ("stream","ditch","drain"): return False
    return (tags.get("natural")=="water" or tags.get("water") in ("lake","reservoir","pond","river","canal","lagoon","oxbow")
            or tags.get("waterway")=="riverbank" or tags.get("landuse")=="reservoir")

def read_water_xml(stream):
    """Hydrology-only pass. The base road graph and its cache remain untouched."""
    layer=Map()
    nodes={}; ways={}; relations=0; missing=0; open_runs=0
    start=last=time.monotonic(); count=0
    events=ET.iterparse(stream,events=("start","end"))
    _,root=next(events); depth=1
    for event,elem in events:
        if event=="start":
            depth+=1; continue
        if depth==2:
            count+=1
            if count%8192==0 and time.monotonic()-last>=2:
                last=time.monotonic()
                print(f"  Water import: {len(nodes):,} nodes, {len(ways):,} ways, {relations:,} relations ({last-start:.0f}s)",flush=True)
            if elem.tag=="node":
                nodes[int(elem.attrib["id"])]=project(float(elem.attrib["lat"]),float(elem.attrib["lon"]))
            elif elem.tag=="way":
                ways[int(elem.attrib["id"])]=array("q",(int(n.attrib["ref"]) for n in elem.findall("nd")))
            elif elem.tag=="relation":
                tags={t.attrib["k"]:t.attrib["v"] for t in elem.findall("tag")}
                if water_relation(tags):
                    relations+=1
                    roles={"outer":[], "inner":[]}
                    for member in elem.findall("member"):
                        role=member.get("role") or "outer"
                        if role not in roles or member.get("type")!="way": continue
                        refs=ways.get(int(member.attrib["ref"]))
                        if refs is None:
                            missing+=1; continue
                        roles[role].extend(shore_parts(refs,nodes))
                    outer=list(stitch_shores(roles["outer"]))
                    inner=list(stitch_shores(roles["inner"]))
                    outer_points=[[nodes[n] for n in r] for r in outer]
                    overview=geometry_bounds(outer_points)
                    # Open lake arcs occur along extract boundaries. Use the
                    # available outer shore extent, but never draw a fake closure.
                    lake_like=tags.get("water") not in ("river","canal") and tags.get("waterway")!="riverbank"
                    name=tags.get("name","")
                    for role,rings,geometries in (("outer",outer,outer_points),("inner",inner,([nodes[n] for n in r] for r in inner))):
                        for refs,pts in zip(rings,geometries):
                            if refs[0]==refs[-1] and len(refs)>=4:
                                layer.add(WATER_AREA, "\x01"+elem.attrib["id"]+":"+role+":"+name,pts)
                            else:
                                open_runs+=1
                                proxy=overview if role=="outer" and lake_like else geometry_bounds([pts])
                                # Rivers don't inherit the size of a relation
                                # spanning hundreds of narrow fragments.
                                layer.add(WATER_SHORE if lake_like else WATER_AREA,name,pts,proxy if lake_like else (0.,0.))
            root.clear()
        depth-=1
    layer.db.commit()
    print(f"Water relations: {relations:,}; {len(layer.features):,} shorelines ({open_runs:,} open), {missing:,} missing member ways",flush=True)
    return layer

def import_water(path):
    print("Importing water multipolygons and available shoreline fragments...",flush=True)
    if str(path).endswith(".pbf"):
        # Keep referenced ways/nodes, including untagged shorelines.
        cmd=["osmium","tags-filter",str(path),"r/natural=water","r/water=lake,reservoir,pond,river,canal,lagoon,oxbow",
             "r/waterway=riverbank","r/landuse=reservoir","-f","osm"]
        proc=subprocess.Popen(cmd,stdout=subprocess.PIPE)
        try:
            layer=read_water_xml(proc.stdout)
        finally:
            proc.stdout.close()
            rc=proc.wait()
            if rc: raise RuntimeError(f"osmium tags-filter exited with status {rc}")
        return layer
    with open(path,"rb") as stream:
        return read_water_xml(stream)


def import_map(path,routing=False):
    data = Map(routing)
    if path.endswith(".pbf"):
        # Stream XML from the osmium CLI rather than depending on a Python GIS stack.
        proc = subprocess.Popen(["osmium", "cat", path, "-f", "osm"], stdout=subprocess.PIPE)
        try:
            load_xml(proc.stdout, data)
        finally:
            proc.stdout.close()
            rc = proc.wait()
        if rc:
            raise RuntimeError("osmium cat exited with status {}".format(rc))
    else:
        with open(path, "rb") as f:
            load_xml(f, data)
    return data


# Persistent local SQLite cache (no executable pickle data).
CACHE_VERSION=1
def cache_key(path,routing):
    p=Path(path).resolve()
    st=p.stat()
    return json.dumps([CACHE_VERSION,str(p),st.st_size,st.st_mtime_ns,bool(routing)])

def open_cache(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)
    # Bound the SQLite page cache (per connection); let the OS cache disk pages.
    db.execute("PRAGMA cache_size=-32768")
    db.execute("PRAGMA mmap_size=0")
    return db


def use_disk_geometry(data,path):
    db=open_cache(path)
    try:
        features=CachedFeatures(db)
    except Exception:
        db.close()
        raise
    old=data.db
    data.db=db
    data.features=features
    if data.graph: data.graph.db=db
    old.close()


def load_cache(path,key,routing):
    db=open_cache(path)
    try:
        row=db.execute("SELECT key FROM retromap_cache").fetchone()
        if not row or row[0]!=key:
            db.close(); return None
        if not has_class_index(db):
            db.close()
            upgrade_class_index(path,key)
            db=open_cache(path)
            row=db.execute("SELECT key FROM retromap_cache").fetchone()
            if not row or row[0]!=key:
                db.close(); return None
        data=Map(routing,db,True)
        data.features=CachedFeatures(db)
        print(f"Using {len(data.features):,} disk-backed map features",flush=True)
        if data.graph:
            print("Restoring cached routing graph into packed arrays...",flush=True)
            data.graph=PackedRoadGraph.from_cache(db)
        return data
    except Exception:
        db.close(); raise

def save_cache(path,key,data):
    dest=Path(path).expanduser().resolve()
    dest.parent.mkdir(parents=True,exist_ok=True)
    # A user-supplied cache path must not overwrite unrelated files.
    if dest.exists():
        with sqlite3.connect(dest.as_uri()+"?mode=ro",uri=True) as old:
            old.execute("SELECT key FROM retromap_cache").fetchone()
    fd,tmp=tempfile.mkstemp(prefix=dest.name+".",dir=dest.parent)
    os.close(fd)
    try:
        with sqlite3.connect(tmp) as db:
            data.db.backup(db)
            db.execute("CREATE TABLE retromap_cache(key TEXT)")
            db.execute("INSERT INTO retromap_cache VALUES(?)",(key,))
            db.execute("CREATE TABLE cached_features(id INTEGER PRIMARY KEY,kind,name,shape BLOB,area,extent)")
            db.executemany("INSERT INTO cached_features VALUES(?,?,?,?,?,?)",(
                (i,k,n,b"".join(struct.pack("<dd",*p) for p in pts),a,e)
                for i,(k,n,pts,a,e) in enumerate(data.features)))
            if data.graph:
                g=data.graph
                db.execute("CREATE TABLE cached_nodes(id INTEGER PRIMARY KEY,x,y)")
                db.executemany("INSERT INTO cached_nodes VALUES(?,?,?)",((n,*p) for n,p in g.points.items()))
                db.execute("CREATE TABLE cached_segments(id INTEGER PRIMARY KEY,u,v,d,f,b,way,name)")
                db.executemany("INSERT INTO cached_segments VALUES(?,?,?,?,?,?,?,?)",((i,*s,g.ways[i],g.names[i]) for i,s in enumerate(g.segments)))
                db.execute("CREATE TABLE cached_turns(kind,node,arrival,departure)")
                db.executemany("INSERT INTO cached_turns VALUES(?,?,?,?)",((kind,n,a,b) for kind,table in enumerate((g.no,g.only)) for (n,a),bs in table.items() for b in (bs or {0})))
            build_class_index(db)
        os.replace(tmp,dest)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def load_water(path,cache=None):
    if not cache: return import_water(path)
    sidecar=Path(str(cache)+".water.sqlite")
    if sidecar.resolve() in (Path(path).resolve(),Path(cache).resolve()): raise ValueError("water cache must differ from source and base cache")
    key="water-v2:"+cache_key(path,False)
    if sidecar.exists():
        layer=load_cache(sidecar,key,False)
        if layer is not None:
            print(f"Water cache hit: {len(layer.features):,} shorelines",flush=True)
            return layer
    layer=import_water(path)
    if key!="water-v2:"+cache_key(path,False): raise ValueError("OSM file changed during water import")
    print("Saving water shoreline cache...",flush=True)
    save_cache(sidecar,key,layer)
    use_disk_geometry(layer,sidecar)
    return layer

def load_aeroways(path,cache=None):
    key="aeroway-v1:"+cache_key(path,False)
    sidecar=Path(str(cache)+".aero.sqlite") if cache else None
    if sidecar and sidecar.resolve() in (Path(path).resolve(),Path(cache).resolve()):
        raise ValueError("aeroway cache must differ from source/base cache")
    if sidecar and sidecar.exists():
        layer=load_cache(sidecar,key,False)
        if layer is not None: return layer
    layer=Map()
    if str(path).endswith(".pbf"):
        proc=subprocess.Popen(["osmium","tags-filter",str(path),"w/aeroway=runway,taxiway,apron,helipad","-f","osm"],stdout=subprocess.PIPE)
        try: load_xml(proc.stdout,layer,aero_only=True)
        finally:
            proc.stdout.close()
            if proc.wait(): raise RuntimeError("aeroway osmium filter failed")
    else:
        with open(path,"rb") as stream: load_xml(stream,layer,aero_only=True)
    if key!="aeroway-v1:"+cache_key(path,False): raise ValueError("OSM changed during aeroway import")
    if sidecar:
        save_cache(sidecar,key,layer)
        use_disk_geometry(layer,sidecar)
    print(f"Aeroways: {len(layer.features):,} features",flush=True)
    return layer

def load(path,routing=False,cache=None):
    if not cache:
        water=load_water(path)
        data=import_map(path,routing)
        if data.graph: data.graph=PackedRoadGraph.from_graph(data.graph)
        data.water=water
        return data
    cache=Path(cache).expanduser().resolve()
    if cache==Path(path).resolve(): raise ValueError("cache must differ from source")
    key=cache_key(path,routing)
    # Load filtered hydrology first so its temporary node/way dictionaries
    # are released before the much larger routing graph is restored.
    water=load_water(path,cache)
    if cache_key(path,routing)!=key: raise ValueError("OSM file changed during water import")
    if cache.exists():
        data=load_cache(cache,key,routing)
        if data is not None:
            print(f"Cache hit: {len(data.features):,} features"+(f", {len(data.graph.segments):,} road segments" if data.graph else ""),flush=True)
            data.water=water
            return data
        print("Map cache stale; rebuilding...",flush=True)
    data=import_map(path,routing)
    if cache_key(path,routing)!=key:
        raise ValueError("OSM file changed during import")
    print("Saving map and routing cache...",flush=True)
    save_cache(cache,key,data)
    # Drop the import graph before reopening the cache, rather than holding
    # both the object graph and the packed graph at once.
    data.graph=None
    use_disk_geometry(data,cache)
    print("Cache saved; using disk-backed map features",flush=True)
    if routing: data.graph=PackedRoadGraph.from_cache(data.db)
    data.water=water
    return data


def demo(routing=False):
    data = Map(routing)
    cx, cy = project(43.75, -79.58)
    def add(k, name, p):
        data.add(k,name,[(cx+x,cy+y) for x,y in p])
    add(PARK, "Demo Park", [(-1600,-1100),(-400,-1100),(-400,100),(-1600,100),(-1600,-1100)])
    add(WATER, "Demo Creek", [(-7000,2000),(-3000,1000),(-1600,-300),(-600,-800),(400,-2000),(700,-7000)])
    add(MOTORWAY, "Demo Expressway", [(-8000,-2300),(0,-1700),(8000,-2200)])
    for i in range(-4,5):
        add(MAIN if i==0 else LOCAL, "Demo Avenue {}".format(i+5), [(-3500,i*550),(3500,i*550)])
        add(SECONDARY if i==0 else LOCAL, "Demo Street {}".format(i+5), [(i*650,-2800),(i*650,2800)])
    add(MAIN, "Diagonal Avenue", [(-3600,-2800),(3600,2800)])
    add(SERVICE, "Demo Access Road", [(700,850),(1400,850),(1400,2100)])
    for x in range(800,1400,90):
        add(PARKING, "", [(x,850),(x,1400)])
    add(PATH, "Demo Footpath", [(-900,-800),(-400,-100),(-100,250)])
    add(RAIL, "Demo Railway", [(-7000,-5000),(-2400,-1000),(0,650),(2700,2400),(7000,6500)])
    if data.graph:
        nodes={(i+4)*9+j+4:(cx+i*650,cy+j*550) for i in range(-4,5) for j in range(-4,5)}
        for i in range(9):
            data.graph.add_way([i*9+j for j in range(9)],nodes,{"highway":"primary" if i==4 else "residential","name":f"Demo Street {i+1}"},i+1)
            data.graph.add_way([j*9+i for j in range(9)],nodes,{"highway":"primary" if i==4 else "residential","name":f"Demo Avenue {i+1}"},i+10)
        data.graph.finish()
        data.graph=PackedRoadGraph.from_graph(data.graph)
    data.db.commit()
    return data


def clip(a, b, w, h):
    """Liang-Barsky clipping in screen space, including segments crossing the entire view."""
    x,y = a
    dx,dy = b[0]-x,b[1]-y
    lo,hi = 0.0,1.0
    for p,q in ((-dx,x),(dx,w-1-x),(-dy,y),(dy,h-1-y)):
        if p == 0:
            if q < 0:
                return None
        else:
            t = q/p
            if p < 0:
                lo = max(lo,t)
            else:
                hi = min(hi,t)
            if lo > hi:
                return None
    def quant(t):
        return (max(0,min(w-1,round(x+t*dx))),max(0,min(h-1,round(y+t*dy))))
    return quant(lo),quant(hi)


def paths(points, w, h):
    run = []
    for a,b in zip(points,points[1:]):
        segment = clip(a,b,w,h)
        if segment is None:
            if len(run)>1:
                yield run
            run=[]
            continue
        a,b = segment
        if run and run[-1] != a:
            if len(run)>1:
                yield run
            run=[]
        if not run:
            run=[a]
        if b!=run[-1]:
            # Drop exactly collinear intermediate points, but not reversals.
            if len(run)>1:
                u,v=run[-2],run[-1]
                dx,dy=v[0]-u[0],v[1]-u[1]
                ex,ey=b[0]-v[0],b[1]-v[1]
                if dx*ey==dy*ex and dx*ex+dy*ey>0:
                    run.pop()
            run.append(b)
    if len(run)>1:
        yield run


def simplify_screen(points, tolerance):
    """Iterative Douglas-Peucker, preserving endpoints and viewport clipping."""
    if len(points)<=2:
        return points
    keep={0,len(points)-1}
    stack=[(0,len(points)-1)]
    tol2=tolerance*tolerance
    while stack:
        lo,hi=stack.pop()
        ax,ay=points[lo]
        bx,by=points[hi]
        dx,dy=bx-ax,by-ay
        length2=dx*dx+dy*dy
        furthest,best=-1,tol2
        for i in range(lo+1,hi):
            x,y=points[i][0]-ax,points[i][1]-ay
            t=max(0,min(1,(x*dx+y*dy)/length2)) if length2 else 0
            dist=(x-t*dx)**2+(y-t*dy)**2
            if dist>best:
                furthest,best=i,dist
        if furthest>=0:
            keep.add(furthest)
            stack.extend(((lo,furthest),(furthest,hi)))
    return [points[i] for i in sorted(keep)]


def merge_major_roads(groups,kinds=(MOTORWAY,MAIN,SECONDARY)):
    """Join same-class/name degree-two endpoints without inventing edges.
    Preserve junctions and simplify the resulting chains, then re-chunk."""
    sets=defaultdict(list)
    result=[]
    for kind,name,pts,length in groups:
        if kind in kinds:
            sets[kind,name].append(pts)
        else:
            result.append((kind,name,pts,length))
    for (kind,name),lines in sets.items():
        ends=defaultdict(list)
        for i,pts in enumerate(lines):
            ends[pts[0]].append(i)
            ends[pts[-1]].append(i)
        seen=set()
        # Start at junctions/dead ends, then deal with closed loops.
        order=sorted(range(len(lines)),key=lambda i: all(len(ends[p])==2 for p in (lines[i][0],lines[i][-1])))
        for i in order:
            if i in seen: continue
            pts=lines[i][:]
            seen.add(i)
            if len(ends[pts[0]])==2 and len(ends[pts[-1]])!=2:
                pts.reverse()
            while len(ends[pts[-1]])==2:
                next_ids=[j for j in ends[pts[-1]] if j not in seen]
                if not next_ids: break
                j=next_ids[0]; nxt=lines[j]; seen.add(j)
                if nxt[0]!=pts[-1]: nxt=nxt[::-1]
                pts.extend(nxt[1:])
            # Original endpoints on every OSM fragment may be road junctions.
            # Merge to save record overhead, not to remove these vertices.
            for start in range(0,len(pts)-1,254):
                part=pts[start:start+255]
                length=sum(math.hypot(b[0]-a[0],b[1]-a[1]) for a,b in zip(part,part[1:]))
                result.append((kind,name,part,length))
    return result


# Road labels use separate, more tolerant geometry. Never simplify or join
# the actual display geometry merely to obtain a label baseline.
LABEL_ROADS={MOTORWAY,MAIN,SECONDARY,LOCAL,SERVICE}
REPEAT_ROADS={MOTORWAY,MAIN,SECONDARY}


# Display-only English road suffixes. Do not abbreviate words in the
# actual name (e.g. Avenue Road -> Avenue Rd), routing or geocoding.
ROAD_SUFFIXES={
    "street":"St", "road":"Rd", "avenue":"Ave", "boulevard":"Blvd",
    "drive":"Dr", "crescent":"Cres", "court":"Ct", "lane":"Ln",
    "place":"Pl", "terrace":"Ter", "parkway":"Pkwy", "trail":"Trl",
    "highway":"Hwy", "expressway":"Expy", "freeway":"Fwy",
    "circle":"Cir", "square":"Sq", "gardens":"Gdns", "grove":"Grv",
    "heights":"Hts", "close":"Cl", "point":"Pt",
}
ROAD_DIRECTIONS={
    "north":"N", "south":"S", "east":"E", "west":"W",
    "northeast":"NE", "northwest":"NW", "southeast":"SE", "southwest":"SW",
}
SHORT_ROAD_SUFFIXES={s.lower() for s in ROAD_SUFFIXES.values()}
SHORT_ROAD_DIRECTIONS={s.lower():s for s in ROAD_DIRECTIONS.values()}


def abbreviate_road_name(name):
    words=name.split()
    if len(words)<2: return name
    def short(word,abbr):
        return abbr.upper() if word.isupper() else abbr
    # A directional suffix only counts after a recognized road type.
    end=len(words)-1
    key=words[end].lower().rstrip(".")
    direction=ROAD_DIRECTIONS.get(key) or SHORT_ROAD_DIRECTIONS.get(key)
    if direction and end>=2:
        suffix=words[end-1].lower().rstrip(".")
        if suffix in ROAD_SUFFIXES or suffix in SHORT_ROAD_SUFFIXES:
            words[end]=short(words[end],direction)
            end-=1
    abbr=ROAD_SUFFIXES.get(words[end].lower())
    if abbr and end>0:
        words[end]=short(words[end],abbr)
    # Numbered highways often have the road type at the beginning instead.
    # Don't change proper names such as Highway of Heroes.
    if (words[0].lower()=="highway" and
            re.fullmatch(r"[0-9]+[A-Za-z]?",words[1]) and
            (len(words)==2 or (len(words)==3 and
             (words[2].lower() in ROAD_DIRECTIONS or
              words[2].upper() in ROAD_DIRECTIONS.values())))):
        words[0]=short(words[0],"Hwy")
        if len(words)==3 and words[2].lower() in ROAD_DIRECTIONS:
            words[2]=short(words[2],ROAD_DIRECTIONS[words[2].lower()])
    return " ".join(words)


def label_baselines(pts,dhgr,tw):
    """Longest approximately straight runs in physical screen pixels."""
    physical=[(x/2,y) for x,y in pts] if dhgr else pts
    simple=simplify_screen(physical,1.7 if dhgr else 2.2)
    choices=[]
    for a,b in zip(simple,simple[1:]):
        dx,dy=b[0]-a[0],b[1]-a[1]
        length=math.hypot(dx,dy)
        # A modest overhang is preferable to hiding a whole street name.
        if length<tw*0.58: continue
        if dx<0 or (dx==0 and dy>0): a,b=b,a; dx,dy=-dx,-dy
        choices.append((length,a,b,math.atan2(dy,dx)))
    return sorted(choices,key=lambda c:-c[0])[:8]


def add_way_labels(out,selected,w,h,profile,mpp,budget,wire_style,cancelled):
    dhgr=profile in ("DHGR","DHGRR")
    rot_a2=profile=="DHGRR"
    retro=profile in ("HGR","DHGR","DHGRR")
    rotated=profile in ("X11R","X11F","X11A")
    extended=profile in FILTER_PROFILES
    # Physical width is 280 pixels for DHGR (two dots per physical pixel).
    physical_w=w/2 if dhgr else w
    cap=28 if dhgr else (16 if retro else min(350,max(100,w*h//7000)))
    charw,charh=(6,7) if dhgr else ((5,7) if retro else (7,13))
    eligible=[]
    for g in selected:
        kind,name,pts,length=g
        cutoff=45 if retro else (180 if kind==MOTORWAY else 80 if kind==MAIN else 45)
        if kind in LABEL_ROADS and name and mpp<cutoff:
            eligible.append(g)
    if not eligible or len(out)+10>budget: return True
    # Join consecutive same-name fragments at degree-two endpoints just for
    # labels, including local streets. Keep distinct classes for filtering.
    candidates=merge_major_roads(eligible,LABEL_ROADS)
    candidates.sort(key=lambda g:(-PRIORITY[g[0]],-g[3]))
    boxes=[]; centres=defaultdict(list)

    def place(kind,name,pts,repeat=False):
        raw=abbreviate_road_name(name).encode("ascii","replace")[:(36 if dhgr else 63)]
        tw=len(raw)*charw
        if not raw or tw>max(physical_w,h): return False
        for length,a,b,heading in label_baselines(pts,dhgr,tw):
            # Try middle first; then alternate locations and both sides.
            # Long major roads can be labelled again far from earlier labels.
            fractions=(.5,.28,.72,.12,.88) if length>=tw*1.4 else (.5,.35,.65)
            if repeat and length>400:
                fractions=fractions+tuple(i/10 for i in range(1,10))
            for f in fractions:
                px=a[0]+f*(b[0]-a[0]); py=a[1]+f*(b[1]-a[1])
                if repeat and any(math.hypot(px-x,py-y)<320 for x,y in centres[name]):
                    continue
                for side in (1,-1):
                    angle=round(heading*256/(2*math.pi))%256 if rotated else 0
                    theta=heading if rot_a2 else angle*2*math.pi/256
                    # Offset relative to road direction even for flat text.
                    gap=charh/2+(3 if retro else 5)
                    x=px+side*math.sin(heading)*gap
                    y=py-side*math.cos(heading)*gap
                    if rot_a2:
                        c,s=math.cos(theta),math.sin(theta)
                        bw=2*math.ceil(abs(c)*tw+abs(s)*7)
                        bh=math.ceil(abs(s)*tw+abs(c)*7)
                        xx=round(x*2-bw/2); yy=round(y-bh/2)
                        if not (0<=xx and 0<=yy and 0<bh<256 and xx+bw<=w and yy+bh<=h): continue
                        box=(xx/2-1,yy-1,(xx+bw)/2+1,yy+bh+1)
                    elif rotated or extended:
                        c,s=math.cos(theta),math.sin(theta)
                        bw=math.ceil(abs(c)*tw/2+abs(s)*charh/2)+2
                        bh=math.ceil(abs(s)*tw/2+abs(c)*charh/2)+2
                        xx=round(x); yy=round(y)
                        box=(xx-bw,yy-bh,xx+bw,yy+bh)
                    else:
                        xx=round(x-tw/2); yy=round(y+charh/2)
                        box=(xx-2,yy-charh-2,xx+tw+2,yy+2)
                        if dhgr: xx*=2
                    if box[0]<0 or box[1]<0 or box[2]>=physical_w or box[3]>=h: continue
                    if any(box[0]<q[2] and box[2]>q[0] and box[1]<q[3] and box[3]>q[1] for q in boxes): continue
                    if rot_a2:
                        # Check size before rasterising; only accepted candidates
                        # need the relatively expensive rotated bitmap.
                        if len(out)+8+((bw+7)//8)*bh+1>budget: continue
                        bw,bh,bits=a2font.raster(raw.upper(),theta)
                        record=struct.pack("<BBHHHB",5,wire_style(kind),xx,yy,bw,bh)
                        label=bits
                    elif extended:
                        record=struct.pack("<BBHHBB",STYLED_TEXT,wire_style(kind),xx,yy,angle,len(raw))
                        label=raw
                    elif rotated:
                        record=struct.pack("<BHHBB",ROTEXT,xx,yy,angle,len(raw))
                        label=raw
                    else:
                        record=struct.pack("<BHHB",TEXT,xx,yy,len(raw))
                        label=raw
                    if len(out)+len(record)+len(label)+1>budget: continue
                    out.extend(record); out.extend(label)
                    boxes.append(box); centres[name].append((px,py))
                    return True
        return False

    # Get one of each name on screen before repeating long arterial roads.
    for index,(kind,name,pts,length) in enumerate(candidates):
        if cancelled and index%64==0 and cancelled(): return False
        if len(boxes)>=cap: return True
        if name not in centres: place(kind,name,pts)
    if not retro:
        for index,(kind,name,pts,length) in enumerate(candidates):
            if cancelled and index%64==0 and cancelled(): return False
            if len(boxes)>=cap: break
            if kind in REPEAT_ROADS and name in centres and len(centres[name])<4:
                while len(boxes)<cap and len(centres[name])<4 and place(kind,name,pts,True):
                    pass
    return True


def compile_map(data, lat, lon, span, w, h, profile, cancelled=None, route=None):
    # SQL may scan many bounding boxes before returning a matching row.
    # Keep cancellation responsive even when most features are filtered out.
    if not cancelled:
        return _compile_map(data,lat,lon,span,w,h,profile,cancelled,route)
    dbs=[layer.db for layer in (data,data.water,data.aero)
         if layer is not None and isinstance(layer.features,CachedFeatures)]
    interrupted=False
    def progress():
        nonlocal interrupted
        interrupted=bool(cancelled())
        return int(interrupted)
    try:
        for db in dbs: db.set_progress_handler(progress,10000)
        return _compile_map(data,lat,lon,span,w,h,profile,cancelled,route)
    except sqlite3.OperationalError:
        if interrupted: return None
        raise
    finally:
        for db in dbs: db.set_progress_handler(None,0)


def _compile_map(data, lat, lon, span, w, h, profile, cancelled=None, route=None):
    cx,cy = project(lat,lon)
    # span is horizontal ground metres at latitude of map center.
    scale = span / math.cos(math.radians(lat)) / w
    rot_a2=profile=="DHGRR"
    dhgr=profile in ("DHGR","DHGRR")
    retro=profile=="HGR" or dhgr
    # DHGR pixels are approximately half as wide as they are tall.
    yscale=scale*2 if dhgr else scale
    x0,y1 = cx-scale*w/2,cy+yscale*h/2
    x1,y0 = x0+scale*w,y1-yscale*h
    # Rough screen-scale level of detail; tune with actual cartography later.
    mpp = span/w*(2 if dhgr else 1)
    allowed = {MOTORWAY}
    if mpp < 300: allowed.add(MAIN)
    if mpp < 100: allowed.update((SECONDARY, RAIL))
    allowed.update((WATER_AREA,WATER_COAST,WATER_SHORE))
    allowed.update(kind for kind,limit in WATER_LIMITS.items() if mpp<limit)
    if mpp < 30: allowed.add(LOCAL)
    if mpp < 22: allowed.add(PARK)
    if mpp < 12: allowed.add(SERVICE)
    if mpp < 5: allowed.add(PARKING)
    if mpp < 7: allowed.add(PATH)
    if retro and mpp >= 3: allowed.discard(PATH)
    extended = profile in FILTER_PROFILES
    def wire_style(kind):
        if kind in WATER_KINDS: return WATER
        if kind in AERO_KINDS: return AERO_WIRE[kind]
        return LOCAL if not extended and kind in (SERVICE,PARKING) else kind
    groups = []
    features=data.query(x0,y0,x1,y1,set(allowed),scale if mpp>=8 else None)
    if profile in AERO_PROFILES and data.aero is not None:
        aero_allowed=set()
        if mpp<120: aero_allowed.add(RUNWAY)
        if mpp<30: aero_allowed.update((TAXIWAY,APRON))
        allowed.update(aero_allowed)
        features=chain(features,data.aero.query(x0,y0,x1,y1,aero_allowed))
    for index,(kind,name,geometry,area,extent) in enumerate(features):
        if cancelled and index%128==0 and cancelled():
            return None
        if kind not in allowed:
            continue
        if kind==WATER_AREA and mpp>=8:
            # At broader zooms, retain only water bodies with an appreciable
            # area and effective width on screen. A long narrow strip is not a lake.
            if area<16*scale*scale or area<1.5*extent*scale:
                continue
        if kind==WATER_SHORE and mpp>=8:
            # Incomplete lake relations cannot supply true polygon area.
            # Broad or very long observed shorelines remain recognizable.
            if extent<8*scale or (area<16*scale*scale and extent<40*scale):
                continue
        screen = [((x-x0)/scale,(y1-y)/yscale) for x,y in geometry]
        for pts in paths(screen,w,h):
            if rot_a2 and kind in (MOTORWAY,MAIN,SECONDARY,LOCAL,RAIL):
                pts=simplify_screen(pts,1.0 if mpp>=8 else 0.65)
            if kind in WATER_KINDS and mpp>=12:
                pts=simplify_screen(pts,0.9)
            # Sample very long polylines in bounded chunks, retaining endpoints.
            for start in range(0,len(pts)-1,254):
                part=pts[start:start+255]
                length=sum(math.hypot(b[0]-a[0],b[1]-a[1]) for a,b in zip(part,part[1:]))
                # Suppress tiny non-road outlines at progressively wider scales.
                if (kind in WATER_KINDS or kind==PARK) and mpp>=12 and length<4:
                    continue
                groups.append((kind,name,part,length))
    # Prefer major features when the display list budget is exceeded.
    budget = 32768 if rot_a2 else (8192 if retro else MAX_PAYLOAD)
    route_payload=bytearray()
    if route:
        for pts in paths([((x-x0)/scale,(y1-y)/yscale) for x,y in route.points],w,h):
            pts=simplify_screen(pts,0.8)
            for i in range(0,len(pts)-1,254):
                part=pts[i:i+255]
                route_payload.extend((POLYLINE,ROUTE_STYLE,len(part)))
                for x,y in part: route_payload.extend(struct.pack("<HH",x,y))
        if len(route_payload)+1>budget:
            raise ValueError("route too dense; change zoom")
        budget-=len(route_payload)
    selected=[]
    used=1
    if rot_a2:
        groups=merge_major_roads(groups)
    ranked=sorted(groups,key=lambda g:(-PRIORITY[g[0]],-g[3]))
    if rot_a2:
        # Keep a complete major-road class, rather than dropping short links
        # just because they occupy fewer pixels than the long stretches.
        for kind in sorted({g[0] for g in ranked},key=PRIORITY.get,reverse=True):
            layer=[g for g in ranked if g[0]==kind]
            if kind in (MOTORWAY,MAIN,SECONDARY):
                size=sum(3+4*len(g[2]) for g in layer)
                if size+used<=budget:
                    selected.extend(layer); used+=size
                elif kind==MOTORWAY:
                    # Even the hard limit must not silently break motorways.
                    raise ValueError("motorway layer too dense; zoom in")
                continue
            for g in layer:
                size=3+4*len(g[2])
                if used+size<=budget-(3072 if mpp<45 else 2048):
                    selected.append(g); used+=size
    else:
        for index,g in enumerate(ranked):
            if cancelled and index%128==0 and cancelled():
                return None
            size=3+4*len(g[2])
            if used+size<=budget:
                selected.append(g)
                used+=size
    out=bytearray()
    for index,(kind,name,pts,length) in enumerate(sorted(selected,key=lambda g:PRIORITY[g[0]])):
        if cancelled and index%128==0 and cancelled():
            return None
        out.extend((POLYLINE,wire_style(kind),len(pts)))
        for x,y in pts:
            out.extend(struct.pack("<HH",x,y))
    if not add_way_labels(out,selected,w,h,profile,mpp,budget,wire_style,cancelled):
        return None
    out.extend(route_payload)
    out.append(END)
    return bytes(out)


# Optional Nominatim proxy. No provider is enabled unless explicitly configured.
# Single-threaded TCPServer serializes all lookups from all clients.
class Geocoder:
    def __init__(self, url, cache, contact="", countries="", reverse_url=None):
        parsed=urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http","https") or not parsed.netloc or parsed.fragment or parsed.query:
            raise ValueError("Nominatim URL must be a complete HTTP(S) search endpoint without query")
        self.url=url
        self.reverse_url=reverse_url or (url.rstrip("/")[:-len("/search")]+"/reverse" if url.rstrip("/").endswith("/search") else None)
        if self.reverse_url:
            r=urllib.parse.urlsplit(self.reverse_url)
            if r.scheme not in ("http","https") or not r.netloc or r.fragment or r.query:
                raise ValueError("invalid Nominatim reverse URL")
        self.countries=countries
        self.agent="RetroMap/0.19.2 (personal retro map viewer"+("; "+contact if contact else "")+")"
        self.last_end=None
        if cache != ":memory:":
            path=Path(cache).expanduser()
            path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            fd=os.open(str(path),os.O_CREAT|os.O_RDWR,0o600)
            os.close(fd)
            cache=str(path)
        self.db=sqlite3.connect(cache)
        self.db.execute("CREATE TABLE IF NOT EXISTS search_cache (key TEXT PRIMARY KEY, result TEXT NOT NULL)")
        self.db.commit()

    def fetch(self, key_parts, url, params, convert):
        key=hashlib.sha256(json.dumps(key_parts).encode()).hexdigest()
        row=self.db.execute("SELECT result FROM search_cache WHERE key=?",(key,)).fetchone()
        if row is not None:
            return json.loads(row[0])
        if self.last_end is not None:
            delay=1.1-(time.monotonic()-self.last_end)
            if delay>0: time.sleep(delay)
        req=urllib.request.Request(url+"?"+urllib.parse.urlencode(params),
                                   headers={"User-Agent":self.agent,"Accept":"application/json"})
        print("Nominatim lookup in progress...",flush=True)
        try:
            with urllib.request.urlopen(req,timeout=8) as response:
                raw=response.read(1024*1024+1)
            if len(raw)>1024*1024: raise ValueError("oversized response")
            rows=convert(json.loads(raw))
        except urllib.error.HTTPError as e:
            raise ValueError("Nominatim HTTP %d; try later"%e.code) from None
        except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
            raise ValueError("Nominatim unavailable or invalid response") from None
        finally:
            self.last_end=time.monotonic()
        self.db.execute("INSERT OR REPLACE INTO search_cache VALUES(?,?)",(key,json.dumps(rows)))
        self.db.commit()
        return rows

    @staticmethod
    def label(item):
        label=unicodedata.normalize("NFKD",str(item.get("display_name","")))
        label=" ".join(label.encode("ascii","ignore").decode().split())[:240]
        return "".join(c for c in label if 32<=ord(c)<127) or "Unnamed result"

    def search(self, query):
        query=" ".join(query.split())
        if not query or len(query.encode("utf-8"))>240:
            raise ValueError("enter a nonempty search of at most 240 bytes")
        params={"q":query,"format":"jsonv2","limit":5,"accept-language":"en"}
        if self.countries: params["countrycodes"]=self.countries
        def convert(result):
            if not isinstance(result,list): raise ValueError("unexpected response")
            rows=[]
            for item in result[:5]:
                lat,lon=float(item["lat"]),float(item["lon"])
                if not (-MAX_LAT<=lat<=MAX_LAT and -180<=lon<=180): continue
                span=1000
                try:
                    south,north,west,east=map(float,item["boundingbox"])
                    if all(math.isfinite(v) for v in (south,north,west,east)):
                        span=int(max(500,min(1000000,1.5*max(
                            abs(east-west)*111320*math.cos(math.radians(lat)),
                            abs(north-south)*111320*1.5))))
                except (KeyError,ValueError,TypeError,OverflowError):
                    pass
                rows.append([lat,lon,span,self.label(item)])
            return rows
        return self.fetch([self.url,self.countries,query.casefold()],self.url,params,convert)

    def reverse(self, lat, lon):
        if not self.reverse_url:
            raise ValueError("Reverse endpoint not configured")
        if not (-MAX_LAT<=lat<=MAX_LAT and -180<=lon<=180):
            raise ValueError("invalid coordinates")
        # Roughly metre-level precision; identical lookups share the cache.
        a,b="%.5f"%lat,"%.5f"%lon
        params={"lat":a,"lon":b,"format":"jsonv2","zoom":18,"accept-language":"en"}
        def convert(result):
            if not isinstance(result,dict): raise ValueError("unexpected response")
            return self.label(result) if result.get("display_name") else ""
        return self.fetch(["reverse",self.reverse_url,a,b],self.reverse_url,params,convert)


class LocalFirstGeocoder:
    """Use an explicitly configured remote provider only for empty local results."""
    def __init__(self, local, remote):
        self.local, self.remote = local, remote

    def search(self, query):
        return self.local.search(query) or self.remote.search(query)

    def reverse(self, lat, lon):
        return self.local.reverse(lat, lon) or self.remote.reverse(lat, lon)


def a2_view(data, lat_e6, lon_e6, span, dx, dy, zoom, cancelled=None, rotated=False, route=None):
    """Server-side viewport arithmetic for clients without floating point.
    dx/dy count quarter screen widths/heights; positive dy is north.
    """
    if not (-85051128<=lat_e6<=85051128 and -180000000<=lon_e6<=180000000
            and 10<=span<=10000000 and -4<=dx<=4 and -4<=dy<=4 and zoom in (-1,0,1)):
        raise ValueError("invalid A2MAP viewport")
    lat,lon=lat_e6/1e6,lon_e6/1e6
    cx,cy=project(lat,lon)
    projected=span/math.cos(math.radians(lat))
    cx+=projected*dx/4
    cy+=projected*184*2/560*dy/4
    # Clamp to the Web Mercator domain before converting back to degrees.
    cy=max(-math.pi*R,min(math.pi*R,cy))
    lat=math.degrees(math.atan(math.sinh(cy/R)))
    lon=(math.degrees(cx/R)+180)%360-180
    lat_e6=max(-85051128,min(85051128,round(lat*1e6)))
    lon_e6=round(lon*1e6)
    span=max(10,min(10000000,span//2 if zoom==1 else (span*2 if zoom==-1 else span)))
    payload=compile_map(data,lat_e6/1e6,lon_e6/1e6,span,560,184,"DHGRR" if rotated else "DHGR",cancelled,route)
    return lat_e6,lon_e6,span,payload


class Handler(socketserver.StreamRequestHandler):
    def disconnected(self):
        # A cancelled TCP client shuts down the socket; abandon obsolete work.
        try:
            ready,_,_=select.select([self.connection],[],[],0)
            return bool(ready and not self.connection.recv(1,socket.MSG_PEEK))
        except OSError:
            return True

    def get_route(self, route_id):
        route_id=int(route_id)
        if not route_id: return None
        if route_id not in self.server.map.routes:
            raise ValueError("route expired; calculate again")
        return self.server.map.routes[route_id]

    def plan_route(self,args):
        data=self.server.map
        if not data.graph: raise ValueError("routing disabled; start server with --routing")
        if len(args)!=6: raise ValueError("ROUTE fastest|shortest lat1_e6 lon1_e6 lat2_e6 lon2_e6")
        mode=args[1]
        a,b,c,d=map(int,args[2:])
        if not (-85051128<=a<=85051128 and -85051128<=c<=85051128 and -180000000<=b<=180000000 and -180000000<=d<=180000000):
            raise ValueError("invalid route coordinates")
        print(f"Calculating {mode} route from {a/1e6:.6f},{b/1e6:.6f} to {c/1e6:.6f},{d/1e6:.6f}...",flush=True)
        started=time.monotonic()
        route=data.graph.route(project(a/1e6,b/1e6),project(c/1e6,d/1e6),mode,self.disconnected)
        xs,ys=zip(*route.points)
        x=(min(xs)+max(xs))/2; y=(min(ys)+max(ys))/2
        lat=math.degrees(math.atan(math.sinh(y/R))); lon=math.degrees(x/R)
        span=max(750,min(10000000,math.ceil(1.25*max(max(xs)-min(xs),1.6*(max(ys)-min(ys)))*math.cos(math.radians(lat)))))
        rid=data.next_route; data.next_route+=1
        data.routes[rid]=route
        if len(data.routes)>16: data.routes.popitem(last=False)
        print(f"Route {rid}: {route.distance/1000:.2f} km, {route.seconds/60:.1f} min ({time.monotonic()-started:.2f}s, {data.graph.last_visited:,} search states)",flush=True)
        self.wfile.write(("ROUTED %d %d %d %d %d %d\n"%(rid,round(route.distance),round(route.seconds),round(lat*1e6),round(lon*1e6),span)).encode("ascii"))

    def handle(self):
        self.connection.settimeout(15)
        try:
            line=self.rfile.readline(257)
            if not line.endswith(b"\n") or len(line)>256:
                raise ValueError("request too long or incomplete")
            if line.startswith(b"A2VIEW "):
                try:
                    import a2view
                    reply=a2view.reply(self.server,line,self.disconnected)
                except Exception as e:
                    raise ValueError("A2VIEW: "+str(e)) from e
                if reply is not None and not self.disconnected(): self.wfile.write(reply)
                return
            if line.startswith((b"ELEV ",b"ELEV2 ")):
                import elevation
                cmd,lat,lon,span,w,h=line.decode("ascii").split()
                reply=elevation.compile_elevation(float(lat),float(lon),float(span),int(w),int(h),
                                                  getattr(self.server,"dem",None),hillshade=cmd=="ELEV2")
                if not self.disconnected(): self.wfile.write(reply)
                return
            if line.startswith((b"SCENE ",b"SCENELOD ",b"SCENEMR ",b"SCENEB ")):
                import scenery
                cmd,lat,lon,span,grid=line.decode("ascii").split()
                try:
                    payload=scenery.compile_scene(self.server.map,float(lat),float(lon),float(span),int(grid),
                                                  getattr(self.server,"dem",None),self.disconnected,lod=cmd!="SCENE",adaptive=cmd in ("SCENEMR","SCENEB"),objects=cmd=="SCENEB")
                except Exception as e:
                    raise ValueError("SCENE: "+str(e)) from e
                if payload is not None: self.wfile.write(f"SCENE{3 if cmd=='SCENEB' else 2 if cmd=='SCENEMR' else 1} {len(payload)}\n".encode("ascii")+payload)
                return
            if line.startswith((b"AIR ",b"AIR2 ")):
                source=getattr(self.server,"aircraft",None)
                if source is None: raise ValueError("aircraft disabled; start server with --opensky or --aircraft-demo")
                cmd,lat,lon,span,w,h=line.decode("ascii").split()
                self.wfile.write(aircraft.compile_aircraft(source,float(lat),float(lon),float(span),int(w),int(h),predict=cmd=="AIR2"))
                return
            if line.startswith(b"TURN "):
                _,rid,index=line.decode("ascii").split()
                route=self.get_route(rid)
                index=int(index)
                if route is None or not 0<=index<len(route.steps):
                    raise ValueError("invalid turn index")
                x,y=route.turn_points[index]
                lat=max(-85051128,min(85051128,round(math.degrees(math.atan(math.sinh(y/R)))*1e6)))
                lon=max(-180000000,min(180000000,round(math.degrees(x/R)*1e6)))
                text,metres,seconds=route.steps[index]
                text=" ".join(text.split()).encode("ascii","replace")[:80]
                self.wfile.write(f"TURN {index} {len(route.steps)} {lat} {lon} {round(metres)} {round(seconds)}\n".encode("ascii")+text+b"\n")
                return
            if line.startswith(b"DIRECTIONS "):
                _,rid=line.decode("ascii").split()
                route=self.get_route(rid)
                if route is None: raise ValueError("no route")
                self.wfile.write(f"STEPS {len(route.steps)}\n".encode("ascii"))
                for text,metres,seconds in route.steps:
                    text=" ".join(text.split()).encode("ascii","replace")[:160]
                    self.wfile.write(f"{round(metres)} {round(seconds)} ".encode("ascii")+text+b"\n")
                return
            if line.startswith(b"ROUTE "):
                self.plan_route(line.decode("ascii").split())
                return
            if line.startswith((b"A2MAP ",b"A2MAP2 ")):
                args=line.decode("ascii").split()
                if len(args) not in (7,8): raise ValueError("A2MAP lat_e6 lon_e6 span dx dy zoom")
                a,b,span,payload=a2_view(self.server.map,*map(int,args[1:7]),cancelled=self.disconnected,rotated=args[0]=="A2MAP2",route=self.get_route(args[7]) if len(args)==8 else None)
                if payload is not None:
                    self.wfile.write(("A2OK %d %d %d %d\n"%(a,b,span,len(payload))).encode("ascii")+payload)
                return
            if line.startswith(b"REVERSE "):
                if self.server.geocoder is None:
                    raise ValueError("Search disabled; configure --geocode-cache or --nominatim-url")
                _,a,b=line.decode("ascii").split()
                label=self.server.geocoder.reverse(float(a),float(b))
                self.wfile.write(("ADDRESS "+label+"\n").encode("ascii"))
                return
            if line.startswith(b"A2FIND "):
                if self.server.geocoder is None:
                    raise ValueError("Search disabled; configure --geocode-cache or --nominatim-url")
                rows=self.server.geocoder.search(line[7:].decode("ascii").strip())
                # Same cached lookup as FIND, integer microdegrees and short
                # two-line labels for a 40-column machine.
                reply="FOUND %d\n"%len(rows)
                for lat,lon,span,label in rows:
                    reply+="%d %d %d %s\n"%(max(-85051128,min(85051128,round(lat*1e6))),round(lon*1e6),span,label[:78])
                self.wfile.write(reply.encode("ascii"))
                return
            if line.startswith(b"FIND "):
                if self.server.geocoder is None:
                    raise ValueError("Search disabled; configure --geocode-cache or --nominatim-url")
                rows=self.server.geocoder.search(line[5:].decode("utf-8").strip())
                reply="FOUND %d\n"%len(rows)
                for lat,lon,span,label in rows:
                    reply+="%.8f\t%.8f\t%d\t%s\n"%(lat,lon,span,label)
                self.wfile.write(reply.encode("ascii"))
                return
            args=line.decode("ascii").split()
            if len(args) not in (7,8): raise ValueError("expected MAP lat lon span width height profile [route_id]")
            cmd,lat,lon,span,w,h,profile=args[:7]
            route=self.get_route(args[7]) if len(args)==8 else None
            lat,lon,span=float(lat),float(lon),float(span)
            w,h=int(w),int(h)
            if cmd!="MAP" or profile not in ("X11","X11R","HGR","SHR","DHGR")+FILTER_PROFILES:
                raise ValueError("expected MAP lat lon span width height X11|X11R|X11F|X11FL|X11A|X11AL|HGR|SHR|DHGR")
            if not (-MAX_LAT<=lat<=MAX_LAT and -180<=lon<=180 and 10<=span<=10000000 and 16<=w<=4096 and 16<=h<=4096):
                raise ValueError("invalid viewport")
            description="%s %.5f %.5f %.0fm %dx%d %s"%(self.client_address[0],lat,lon,span,w,h,profile)
            started=time.monotonic()
            print("Compiling map: "+description,flush=True)
            payload=compile_map(self.server.map,lat,lon,span,w,h,profile,self.disconnected,route)
            elapsed=time.monotonic()-started
            if payload is None:
                print(f"Map cancelled: {description} ({elapsed:.2f}s)",flush=True)
                return
            print(f"Compiled map: {description}: {len(payload)} bytes ({elapsed:.2f}s)",flush=True)
            try:
                self.wfile.write(("OK %d %d\n"%(5 if profile in AERO_PROFILES else (4 if route else (3 if profile in FILTER_PROFILES else (2 if profile=="X11R" else 1))),len(payload))).encode("ascii")+payload)
            except OSError as e:
                print(f"Map send failed: {description}: {e}",flush=True)
                return
        except (ValueError, UnicodeError) as e:
            try:
                self.wfile.write(("ERR "+str(e)+"\n").encode("ascii","replace"))
            except OSError:
                pass
        except OSError:
            pass


class Server(socketserver.TCPServer):
    allow_reuse_address=True


def main():
    p=argparse.ArgumentParser(description="RetroMap 0.22: 2D map and elevation scenery server")
    p.add_argument("file",nargs="?",help="node-first .osm XML or regional .osm.pbf (requires osmium CLI)")
    p.add_argument("--demo",action="store_true",help="synthetic test map; no OSM download needed")
    p.add_argument("--routing",action="store_true",help="Build offline experimental car routing graph")
    p.add_argument("--prepare-only",action="store_true",help="Build map, water and aeroway caches, then exit without listening")
    p.add_argument("--cache",help="SQLite map and graph cache (optional; invalidated by source changes)")
    p.add_argument("--aero-source",help="Optional separate OSM PBF/XML source for aeroways; base map/routing cache unaffected")
    p.add_argument("--dem",help="Local elevation GeoTIFF or VRT (metres; SCENE and ELEV)")
    p.add_argument("--demo-terrain",action="store_true",help="Synthetic hills with --demo")
    p.add_argument("--bind",default="127.0.0.1")
    p.add_argument("--port",type=int,default=8765)
    p.add_argument("--geocode-cache",help="Local offline geocoding SQLite cache (geocode.py)")
    p.add_argument("--nominatim-url",help="Explicitly enable a Nominatim search endpoint (see README policy)")
    p.add_argument("--nominatim-reverse-url",help="Override reverse endpoint (normally inferred from /search)")
    p.add_argument("--nominatim-contact",default="",help="Optional contact in identifying HTTP User-Agent")
    p.add_argument("--nominatim-countries",default="",help="Optional countrycodes filter, e.g. ca")
    p.add_argument("--search-cache",default="~/.cache/retromap/nominatim.sqlite3",help="Persistent geocoding cache")
    air=p.add_mutually_exclusive_group()
    air.add_argument("--opensky",action="store_true",help="Enable experimental OpenSky overlay (see provider terms)")
    air.add_argument("--aircraft-demo",action="store_true",help="Enable synthetic aircraft, no network")
    p.add_argument("--opensky-credentials",help="OAuth client credentials JSON, server only")
    p.add_argument("--opensky-interval",type=int,help="Seconds between OpenSky requests (default 240/30, minimum 10/5 anonymous/authenticated)")
    p.add_argument("--building-cache",help="Optional separate building SQLite cache (buildings.py)")
    args=p.parse_args()
    if bool(args.file)==args.demo:
        p.error("supply either a map file or --demo")
    if args.prepare_only and (args.demo or not args.cache):
        p.error("--prepare-only requires a map file and --cache")
    if args.demo and args.aero_source:
        p.error("--aero-source requires a map file, not --demo")
    if args.aero_source and not Path(args.aero_source).is_file():
        p.error("--aero-source file does not exist")
    if not args.opensky and (args.opensky_credentials or args.opensky_interval is not None):
        p.error("OpenSky credentials/interval require --opensky")
    try:
        source=aircraft.OpenSky(args.opensky_credentials,args.opensky_interval) if args.opensky else (aircraft.DemoAircraft() if args.aircraft_demo else None)
    except (OSError,ValueError) as e:
        p.error(str(e))
    data=demo(args.routing) if args.demo else load(args.file,args.routing,args.cache)
    if args.demo_terrain and (not args.demo or args.dem): p.error("--demo-terrain requires --demo and excludes --dem")
    if args.demo:
        data.aero=Map()
        cx,cy=project(43.75,-79.58)
        data.aero.add(RUNWAY,"Demo runway",[(cx-1800,cy+1600),(cx+1500,cy+2600)])
        data.aero.add(TAXIWAY,"Demo taxiway",[(cx-1800,cy+1500),(cx+1500,cy+2500)])
        data.aero.add(APRON,"Demo apron",[(cx+1300,cy+2400),(cx+1750,cy+2400),(cx+1750,cy+2200),(cx+1300,cy+2200),(cx+1300,cy+2400)])
        data.add(WATER_AREA,"Demo River",[(cx-3500,cy-950),(cx-1000,cy-500),(cx+850,cy+260),(cx+3500,cy+480),
                 (cx+3500,cy+580),(cx+850,cy+360),(cx-1000,cy-400),(cx-3500,cy-850),(cx-3500,cy-950)])
    else:
        data.aero=load_aeroways(args.aero_source or args.file,args.cache)
    dem="demo" if args.demo_terrain else args.dem
    if args.dem:
        try:
            import scenery
            scenery.validate_dem(args.dem)
        except (ImportError,OSError,ValueError) as e: p.error(str(e))
    if args.prepare_only:
        print("Map, water and aeroway caches ready",flush=True)
        return
    with Server((args.bind,args.port),Handler) as server:
        server.dem=dem
        server.map=data
        if args.building_cache:
            from buildings import BuildingCache
            try:data.buildings=BuildingCache(args.building_cache)
            except (OSError,ValueError,sqlite3.Error) as e:p.error(str(e))
            print("Building cache enabled",flush=True)
        server.aircraft=source
        print("Aircraft overlay: "+("OpenSky (on demand)" if args.opensky else "synthetic" if args.aircraft_demo else "disabled"),flush=True)
        try:
            online=Geocoder(args.nominatim_url,args.search_cache,args.nominatim_contact,args.nominatim_countries,args.nominatim_reverse_url) if args.nominatim_url else None
            local=None
            if args.geocode_cache:
                from geocode import OfflineGeocoder
                local=OfflineGeocoder(args.geocode_cache)
            server.geocoder=LocalFirstGeocoder(local,online) if local and online else local or online
        except (ImportError,OSError,ValueError,sqlite3.Error) as e:
            p.error(str(e))
        print("Search: "+("offline with explicit Nominatim fallback" if local and online else
                          "offline" if local else "Nominatim (configured endpoint; user submissions only)" if online else "disabled"),flush=True)
        print("RetroMap 0.22 listening on %s:%d"%(args.bind,args.port),flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    main()
