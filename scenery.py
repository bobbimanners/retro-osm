"""RetroView SCENE1 / SCENE2 compiler. Modern-host-only GIS dependencies are lazy.
All coordinates are tile-local projected metres; client interpolates heights
on exactly the same terrain triangles as this compiler.
"""
import math
import struct
from collections import defaultdict

MAX_BYTES=4*1024*1024
MAX_FACES=100000
R=6378137.0

def validate_dem(path):
    try:
        import rasterio
        with rasterio.open(path) as src:
            if not src.crs or not src.count: raise ValueError("DEM needs a CRS and elevation band")
    except ImportError as e:
        raise ValueError("Install rasterio on the map server for --dem") from e
    except Exception as e:
        raise ValueError("Cannot open DEM: "+str(e)) from e

def elevations(dem,cx,cy,merc_span,grid):
    if not dem: return [0]*((grid+1)**2),0
    if dem=="demo":
        return [round(100*(160+35*math.sin((cx+(i/grid-.5)*merc_span)/1400)
                                   *math.cos((cy+(j/grid-.5)*merc_span)/1100)))
                for j in range(grid+1) for i in range(grid+1)],2
    try:
        import numpy as np
        import rasterio
        from rasterio.warp import reproject,Resampling
        from rasterio.transform import from_origin
        step=merc_span/grid
        dst=np.full((grid+1,grid+1),np.nan,dtype="float32")
        # Pixel centres match triangle vertices; raster rows north -> south.
        with rasterio.open(dem) as src:
            reproject(source=rasterio.band(src,1),destination=dst,
                      src_transform=src.transform,src_crs=src.crs,src_nodata=src.nodata,
                      dst_transform=from_origin(cx-merc_span/2-step/2,cy+merc_span/2+step/2,step,step),
                      dst_crs="EPSG:3857",dst_nodata=np.nan,resampling=Resampling.bilinear)
        if not np.isfinite(dst).all():
            raise ValueError("DEM does not cover the entire scene; use a larger DEM or smaller -s")
        if np.min(dst)<-12000 or np.max(dst)>12000: raise ValueError("DEM heights outside supported range (metres)")
        return np.rint(dst[::-1]*100).astype("int32").ravel().tolist(),1
    except ImportError as e: raise ValueError("Install rasterio on the map server for --dem") from e
    except Exception as e: raise ValueError("DEM sampling: "+str(e)) from e

def adaptive_mesh(span,quality):
    """Dyadic quadtree, stitched on every shared edge (including >2:1).
    Return integer lattice vertices and CCW triangle indices. Distance
    is to the nearest point of each cell, not its centre.
    """
    from bisect import bisect_left,bisect_right
    units=16384
    mid=units//2
    q=48/quality
    leaves=[]
    def split(x,y,n):
        dx=max(x-mid,mid-x-n,0);dy=max(y-mid,mid-y-n,0)
        distance=math.hypot(dx,dy)*span/units
        target=max(90,0.18*distance)*q
        if n>2 and n*span/units>target:
            h=n//2
            for j in (y,y+h):
                for i in (x,x+h):split(i,j,h)
        else:leaves.append((x,y,n))
    split(0,0,units)
    # All leaf corners on any horizontal/vertical line. A coarse edge must
    # include every fine neighbour corner. No T-junctions; shared heights
    # on the edge even when DEM has considerable relief.
    hlines=defaultdict(set);vlines=defaultdict(set)
    for x,y,n in leaves:
        for a,b in ((x,y),(x+n,y),(x+n,y+n),(x,y+n)):
            hlines[b].add(a);vlines[a].add(b)
    hlines={k:sorted(v) for k,v in hlines.items()}
    vlines={k:sorted(v) for k,v in vlines.items()}
    def between(seq,a,b):
        return seq[bisect_left(seq,a):bisect_right(seq,b)]
    vertices=[];ids={};tri=[]
    def vertex(a):
        if a not in ids:ids[a]=len(vertices);vertices.append(a)
        return ids[a]
    def emit(a,b,c):
        tri.append((vertex(a),vertex(b),vertex(c)))
    for x,y,n in leaves:
        bottom=[(i,y) for i in between(hlines[y],x,x+n)]
        right=[(x+n,j) for j in between(vlines[x+n],y,y+n)]
        top=[(i,y+n) for i in reversed(between(hlines[y+n],x,x+n))]
        left=[(x,j) for j in reversed(between(vlines[x],y,y+n))]
        ring=bottom[:-1]+right[:-1]+top[:-1]+left[:-1]
        if len(ring)==4:
            emit(ring[0],ring[1],ring[2]);emit(ring[0],ring[2],ring[3])
        else:
            center=(x+n//2,y+n//2)
            for a,b in zip(ring,ring[1:]+ring[:1]):emit(center,a,b)
    if len(tri)>50000 or len(vertices)>65534:raise ValueError("adaptive mesh too dense; reduce -k")
    return units,vertices,tri


def adaptive_elevations(dem,cx,cy,ms,units,points):
    """Sample one shared height per vertex. Warp small dyadic subgrids
    rather than a full-resolution raster of the entire scene.
    """
    if not dem:return [0]*len(points),0
    if dem=="demo":
        return [round(100*(160+35*math.sin((cx+(x/units-.5)*ms)/1400)
                               *math.cos((cy+(y/units-.5)*ms)/1100))) for x,y in points],2
    try:
        import numpy as np
        import rasterio
        from rasterio.warp import reproject,Resampling
        from rasterio.transform import from_origin
        groups=defaultdict(list)
        for i,(x,y) in enumerate(points):
            step=math.gcd(math.gcd(x,y),units)
            groups[step].append((i,x//step,y//step))
        heights=[0]*len(points)
        with rasterio.open(dem) as src:
            for step,entries in groups.items():
                xx=[x for _,x,_ in entries]; yy=[y for _,_,y in entries]
                xmin,xmax,ymin,ymax=min(xx),max(xx),min(yy),max(yy)
                pitch=ms*step/units
                dst=np.full((ymax-ymin+1,xmax-xmin+1),np.nan,dtype="float32")
                reproject(source=rasterio.band(src,1),destination=dst,
                          src_transform=src.transform,src_crs=src.crs,src_nodata=src.nodata,
                          dst_transform=from_origin(cx-ms/2+(xmin-.5)*pitch,cy-ms/2+(ymax+.5)*pitch,pitch,pitch),
                          dst_crs="EPSG:3857",dst_nodata=np.nan,resampling=Resampling.bilinear)
                for i,x,y in entries:
                    z=float(dst[ymax-y,x-xmin])
                    if not math.isfinite(z) or abs(z)>12000:
                        raise ValueError("DEM does not cover the entire adaptive scene (or invalid height)")
                    heights[i]=round(z*100)
        return heights,1
    except ImportError as e:raise ValueError("Install rasterio on the map server for --dem") from e


def compile_scene(data,lat,lon,span,grid,dem=None,cancelled=None,lod=False,adaptive=False,objects=False):
    if not (-85.05112878<=lat<=85.05112878 and -180<=lon<=180 and 400<=span<=(200000 if adaptive else 50000) and 4<=grid<=112):
        raise ValueError("invalid SCENE lat lon span grid (grid 4..112)")
    try:
        import shapely as sh
        from shapely.geometry import Polygon,LineString,box
        from shapely.strtree import STRtree
    except ImportError as e: raise ValueError("SCENE requires shapely>=2.1 on map server") from e
    if not hasattr(sh,"constrained_delaunay_triangles"):
        raise ValueError("SCENE requires shapely>=2.1 on map server")
    # Works when mapserver runs as __main__; only constants/project are read.
    import mapserver as m
    cx,cy=m.project(lat,lon); scale=math.cos(math.radians(lat)); ms=span/scale
    half=span/2; x0,y0=cx-ms/2,cy-ms/2
    if adaptive:
        units,points,indices=adaptive_mesh(span,grid)
        height,flags=adaptive_elevations(dem,cx,cy,ms,units,points)
        # Quantize terrain vertices exactly like overlay vertices. Clipping
        # against the quantized XY mesh keeps overlays on identical triangles.
        xy=[(round(x*65535/units),round(y*65535/units)) for x,y in points]
        out=bytearray(struct.pack("<HHH",len(points),len(indices),flags))
        for (x,y),z in zip(xy,height):out.extend(struct.pack("<HHi",x,y,z))
        tri=[]
        for ids in indices:
            out.extend(struct.pack("<HHH",*ids))
            tri.append(Polygon([(xy[i][0]*span/65535,xy[i][1]*span/65535) for i in ids]))
    else:
        height,flags=elevations(dem,cx,cy,ms,grid)
        out=bytearray(struct.pack("<HH",grid,flags))
        out.extend(struct.pack("<"+"i"*len(height),*height))
        step=span/grid
        tri=[]
        for j in range(grid):
            for i in range(grid):
                x=i*step;y=j*step
                tri.append(Polygon([(x,y),(x+step,y),(x+step,y+step)]))
                tri.append(Polygon([(x,y),(x+step,y+step),(x,y+step)]))
    tree=STRtree(tri)
    bounds=[p.bounds for p in tri] if adaptive else None
    tile=box(0,0,span,span); broad=box(-50,-50,span+50,span+50)
    qscale=65535/span
    count=0
    def polygons(g):
        if g.is_empty:return
        if g.geom_type=="Polygon":yield g
        elif hasattr(g,"geoms"):
            for part in g.geoms:yield from polygons(part)
    def emit(cell,kind,p):
        nonlocal count
        if p.area<.02:return
        if p.interiors or len(p.exterior.coords)>256:
            for t in polygons(sh.constrained_delaunay_triangles(p)):emit(cell,kind,t)
            return
        pts=[]
        if adaptive:
            # Triangle-local XY encoding preserves metre-width paths even
            # with a 200km tile. Terrain vertices remain tile-local.
            ax,ay,bx,by=bounds[cell]
            qx,qy=65535/(bx-ax),65535/(by-ay)
        else:ax=ay=0;qx=qy=qscale
        for x,y in list(p.exterior.coords)[:-1]:
            a=(min(65535,max(0,round((x-ax)*qx))),min(65535,max(0,round((y-ay)*qy))))
            if not pts or pts[-1]!=a:pts.append(a)
        if len(pts)>1 and pts[0]==pts[-1]:pts.pop()
        if len(pts)<3:return
        count+=1
        if count>MAX_FACES or len(out)+6+4*len(pts)+(4 if objects else 0)>MAX_BYTES:
            raise ValueError("SCENE too dense; reduce -s or increase terrain cell size (smaller -k)")
        out.extend(struct.pack("<HBB",cell,kind,len(pts)))
        for a in pts:out.extend(struct.pack("<HH",*a))
    def drape(g,k):
        if g.is_empty:return
        g=sh.make_valid(g)
        # Query individual polygons, not the full bounds of a scattered multipolygon.
        for piece in polygons(g):
            cells=tree.query(piece,predicate="intersects")
            if not len(cells):continue
            clips=sh.intersection(piece,[tri[int(i)] for i in cells])
            for i,part in zip(cells,clips):
                for p in polygons(part):emit(int(i),k,p)
    outer=defaultdict(list);inner=defaultdict(list);water=[];park=[];streams=[]
    widths={m.PATH:1.5,m.RAIL:3.5,m.LOCAL:7,m.SECONDARY:10,m.MAIN:15,
            m.MOTORWAY:20,m.SERVICE:5,m.PARKING:3,m.WATER:3,m.WATER_RIVER:12,
            m.WATER_DRAIN:1.5,m.WATER_COAST:2,m.WATER_SHORE:2,m.WATER_AREA:2,
            m.RUNWAY:45,m.TAXIWAY:18,m.APRON:8,m.PARK:1.5}
    allowed=set(m.PRIORITY)-m.AERO_KINDS
    # Same ground-distance limits as RetroView, plus camera movement margin.
    # Square clip is conservative: the client uses actual radial distance.
    # Query by class and region BEFORE SQLite geometry decoding / GEOS draping.
    # Water area/shore/coast and motorways/runways retain the entire tile.
    limits={m.PARK:4500,m.PATH:450,m.RAIL:5000,m.LOCAL:1600,
            m.SECONDARY:3500,m.MAIN:8000,m.SERVICE:650,m.PARKING:500,
            m.TAXIWAY:1800,m.APRON:1200,m.WATER_DRAIN:450,m.WATER:1600}
    margin=min(span*.06,350)+60
    def radius(kind):
        return min(half+50,limits.get(kind,half+50)+margin) if lod else half+50
    clips={kind:box(half-radius(kind),half-radius(kind),
                    half+radius(kind),half+radius(kind)) for kind in widths}
    def features_for(layer,kinds):
        groups=defaultdict(set)
        for kind in kinds: groups[radius(kind)].add(kind)
        for r,classes in groups.items():
            # In-memory Map.query implementations may not filter by class.
            for feature in layer.query(cx-r/scale,cy-r/scale,cx+r/scale,cy+r/scale,classes):
                if feature[0] in classes: yield feature
    from itertools import chain
    features=features_for(data,allowed)
    if getattr(data,"aero",None) is not None:
        features=chain(features,features_for(data.aero,m.AERO_KINDS))
    for index,(kind,name,pts,area,extent) in enumerate(features):
        if cancelled and index%128==0 and cancelled():return None
        coords=[((x-x0)*scale,(y-y0)*scale) for x,y in pts]
        if len(coords)<2 or kind not in widths:continue
        closed=len(coords)>=4 and coords[0]==coords[-1]
        wire=m.AERO_WIRE.get(kind,kind)
        if closed and kind in (m.WATER_AREA,m.PARK,m.RUNWAY,m.TAXIWAY,m.APRON):
            poly=sh.make_valid(Polygon(coords)).intersection(tile)
            if lod: poly=poly.intersection(clips[kind])
            if kind==m.WATER_AREA:
                if name.startswith("\x01"):
                    rid,role,_=name[1:].split(":",2)
                    (inner if role=="inner" else outer)[rid].append(poly)
                else:water.append(poly)
            elif kind==m.PARK:park.append(poly)
            else:drape(poly,wire)
        else:
            # Clip centre lines first to limit work even for huge shorelines.
            g=LineString(coords).intersection(clips[kind] if lod else broad)
            if adaptive and not g.is_empty:
                # Simplify only features wholly away from the detailed centre.
                # Preserve junctions/ends and close-up road shapes.
                distance=g.distance(sh.geometry.Point(half,half))
                if distance>2500:g=g.simplify(min(35,distance/1500),preserve_topology=True)
            if not g.is_empty:
                g=g.buffer(widths[kind]/2,cap_style="flat",join_style="bevel").intersection(tile)
                if kind in m.WATER_KINDS:streams.append(g)
                else:drape(g,wire)
    for rid,parts in outer.items():
        g=sh.union_all(parts)
        if inner[rid]:g=g.difference(sh.union_all(inner[rid]))
        water.append(g)
    # Keep known relation islands dry even if the same outer way was also
    # tagged separately. Linear shore/stream strokes are suppressed inside holes.
    if water or streams:
        g=sh.union_all(water+streams)
        holes=[p for rid,parts in inner.items() if rid in outer for p in parts]
        if holes:g=g.difference(sh.union_all(holes))
        drape(g,2)
    if park:drape(sh.union_all(park),1)
    if cancelled and cancelled():return None
    # Cell 0xffff is terminator; grid never reaches it.
    out.extend(struct.pack("<H",65535))
    if objects:
        if not adaptive:raise ValueError("building objects require adaptive scene")
        import buildings
        # Use precisely the quantized triangle mesh beneath the buildings.
        # ground takes signed local coordinates, matching the object stream.
        def ground(x,y):
            pt=sh.geometry.Point(x+half,y+half)
            cells=tree.query(pt,predicate="intersects")
            if not len(cells):return None
            i=int(cells[0]);ids=indices[i];a,b,c=list(tri[i].exterior.coords)[:3]
            bx,by=b[0]-a[0],b[1]-a[1];cx0,cy0=c[0]-a[0],c[1]-a[1]
            dx,dy=pt.x-a[0],pt.y-a[1];det=bx*cy0-by*cx0
            wb=(dx*cy0-dy*cx0)/det;wc=(bx*dy-by*dx)/det
            return (height[ids[0]]*(1-wb-wc)+height[ids[1]]*wb+height[ids[2]]*wc)/100
        ext=buildings.compile_objects(getattr(data,"buildings",None),cx,cy,scale,span,grid,ground,MAX_BYTES-len(out),cancelled)
        if ext is None:return None
        out.extend(ext)
    return bytes(out)
