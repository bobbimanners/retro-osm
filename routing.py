"""Experimental offline car routing; independent of cartographic decluttering."""
import heapq
import math
import sqlite3
from dataclasses import dataclass

R = 6378137.0
SPEEDS = dict(motorway=100, trunk=90, primary=70, secondary=60,
              tertiary=50, residential=35, unclassified=40,
              living_street=10, service=20, road=30)
SPEEDS.update({k+"_link": min(v, 50) for k,v in list(SPEEDS.items())
               if k in ("motorway","trunk","primary","secondary","tertiary")})

def unit(p):
    lon=p[0]/R
    lat=math.atan(math.sinh(p[1]/R))
    c=math.cos(lat)
    return (R*c*math.cos(lon),R*c*math.sin(lon),R*math.sin(lat))

def length(a,b):
    return 2*R*math.asin(min(1,math.dist(a,b)/(2*R)))

def access(tags, direction=""):
    value="yes"
    for k in ("access","vehicle","motor_vehicle","motorcar"):
        value=tags.get(k,value)
        if direction:
            value=tags.get(k+":"+direction,value)
    return value in ("yes","permissive","designated")

def speed(raw, default):
    try:
        if raw.endswith(" mph"):
            v=float(raw[:-4])*1.609344
        else:
            v=float(raw)
        if math.isfinite(v) and 0<v<=160:
            return v/3.6
    except ValueError:
        pass
    return default/3.6

@dataclass
class Route:
    points: list
    distance: float
    seconds: float

class RoadGraph:
    def __init__(self):
        self.points={}
        self.xyz={}
        self.edges={}
        self.segments=[]
        self.db=sqlite3.connect(":memory:")
        self.db.execute("CREATE VIRTUAL TABLE segments USING rtree(id,minx,maxx,miny,maxy)")

    def add_way(self, refs, nodes, tags):
        h=tags.get("highway","")
        if h not in SPEEDS or tags.get("area")=="yes" or tags.get("service") in ("parking_aisle","driveway"):
            return
        one=tags.get("oneway", "yes" if h in ("motorway","motorway_link") or tags.get("junction")=="roundabout" else "no")
        if one in ("reversible","alternating"):
            return
        f=access(tags,"forward") and one!="-1"
        b=access(tags,"backward") and one not in ("yes","1","true")
        if not (f or b):
            return
        default=SPEEDS[h]
        vf=speed(tags.get("maxspeed:forward",tags.get("maxspeed","")),default) if f else 0
        vb=speed(tags.get("maxspeed:backward",tags.get("maxspeed","")),default) if b else 0
        for u,v in zip(refs,refs[1:]):
            if u==v or u not in nodes or v not in nodes:
                continue
            for n in (u,v):
                if n not in self.points:
                    self.points[n]=nodes[n]
                    self.xyz[n]=unit(nodes[n])
                    self.edges[n]=[]
            a,c=nodes[u],nodes[v]
            d=length(self.xyz[u],self.xyz[v])
            i=len(self.segments)
            self.segments.append((u,v,d,vf,vb))
            self.db.execute("INSERT INTO segments VALUES(?,?,?,?,?)",(i,min(a[0],c[0]),max(a[0],c[0]),min(a[1],c[1]),max(a[1],c[1])))
            if f: self.edges[u].append((v,d,d/vf))
            if b: self.edges[v].append((u,d,d/vb))

    def finish(self):
        self.db.commit()

    def snap(self,p):
        # Regional Mercator data; find the closest legal segment within 1 km.
        c=1/math.cosh(p[1]/R)
        r=1000/c
        best=None
        for (i,) in self.db.execute("SELECT id FROM segments WHERE maxx>=? AND minx<=? AND maxy>=? AND miny<=?",(p[0]-r,p[0]+r,p[1]-r,p[1]+r)):
            u,v,*_=self.segments[i]
            a,b=self.points[u],self.points[v]
            dx,dy=b[0]-a[0],b[1]-a[1]
            denom=dx*dx+dy*dy
            t=max(0,min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/denom)) if denom else 0
            q=(a[0]+t*dx,a[1]+t*dy)
            d=math.dist(p,q)*c
            candidate=(d,i,t,q)
            if best is None or candidate<best: best=candidate
        if best is None or best[0]>1000:
            raise ValueError("no routable road within 1 km")
        return best[1:]

    def route(self,start,end,mode="fastest",cancelled=None):
        if mode not in ("fastest","shortest"):
            raise ValueError("route mode must be fastest or shortest")
        si,st,sp=self.snap(start)
        ei,et,ep=self.snap(end)
        su,sv,sd,sf,sb=self.segments[si]
        eu,ev,ed,ef,eb=self.segments[ei]
        k=1 if mode=="fastest" else 0
        def part(d,v,f):
            return (d*f,d*f/v) if v else (0.,0.)
        def options(u,v,d,f,b,t,depart):
            result=[]
            if t==0: result.append((u,(0.,0.)))
            if t==1: result.append((v,(0.,0.)))
            if depart:
                if f: result.append((v,part(d,f,1-t)))
                if b: result.append((u,part(d,b,t)))
            else:
                if f: result.append((u,part(d,f,t)))
                if b: result.append((v,part(d,b,1-t)))
            return result
        goal={}
        for n,p in options(eu,ev,ed,ef,eb,et,False):
            if n not in goal or p[k]<goal[n][k]: goal[n]=p
        # Chord to snapped destination is admissible for full and partial edges:
        # use an even more conservative heuristic to the legal goal endpoints.
        def heuristic(n):
            return min(math.dist(self.xyz[n],self.xyz[g])/(160/3.6 if k else 1)+p[k]
                       for g,p in goal.items())
        heap=[]; costs={}; prev={}
        def push(n,p,parent):
            if n not in costs or p[k]<costs[n][k]:
                costs[n]=p; prev[n]=parent
                heapq.heappush(heap,(p[k]+heuristic(n),p[k],n))
        for n,p in options(su,sv,sd,sf,sb,st,True): push(n,p,None)
        best=None; last=None
        if si==ei:
            if st==et: best=(0.,0.)
            elif et>st and sf: best=part(sd,sf,et-st)
            elif st>et and sb: best=part(sd,sb,st-et)
        visited=0
        while heap:
            estimate,g,n=heapq.heappop(heap)
            if best is not None and estimate>=best[k]: break
            p=costs[n]
            if g!=p[k]: continue
            visited+=1
            if visited%512==0 and cancelled and cancelled():
                raise ValueError("route cancelled")
            if n in goal:
                z=goal[n]
                candidate=(p[0]+z[0],p[1]+z[1])
                if best is None or candidate[k]<best[k]:
                    best,last=candidate,n
            for v,d,s in self.edges[n]:
                push(v,(p[0]+d,p[1]+s),n)
        if best is None:
            raise ValueError("no connected car route")
        points=[ep]
        while last is not None:
            points.append(self.points[last])
            last=prev[last]
        points.append(sp)
        points.reverse()
        return Route([p for i,p in enumerate(points) if not i or p!=points[i-1]],*best)
