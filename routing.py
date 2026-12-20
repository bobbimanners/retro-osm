"""Experimental offline car routing; independent of cartographic decluttering."""
from array import array
import sys
import heapq
import math
import sqlite3
from dataclasses import dataclass, field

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
    steps: list = field(default_factory=list)

class RoadGraph:
    def __init__(self,db=None,existing=False):
        self.points={}
        self.xyz={}
        self.edges={}
        self.segments=[]
        self.names=[]
        self.ways=array("q")
        self.pending=[]
        self.no={}
        self.only={}
        self.restricted=set()
        self.unsupported=0
        self.db=db if db is not None else sqlite3.connect(":memory:")
        if not existing: self.db.execute("CREATE VIRTUAL TABLE segments USING rtree(id,minx,maxx,miny,maxy)")

    def add_way(self, refs, nodes, tags, way_id=0):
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
            self.add_segment(u,v,d,vf,vb,way_id,tags.get("name") or tags.get("ref") or h.replace("_"," "))

    def add_segment(self,u,v,d,vf,vb,way,name,index=True):
        i=len(self.segments)
        self.segments.append((u,v,d,vf,vb))
        self.names.append(sys.intern(name)); self.ways.append(way)
        a,c=self.points[u],self.points[v]
        if index:
            self.db.execute("INSERT INTO segments VALUES(?,?,?,?,?)",(i,min(a[0],c[0]),max(a[0],c[0]),min(a[1],c[1]),max(a[1],c[1])))
        if vf: self.edges[u].append((v,d,d/vf,i+1))
        if vb: self.edges[v].append((u,d,d/vb,-i-1))

    def add_restriction(self,tags,members):
        if tags.get("type")!="restriction": return
        if {v.strip() for v in tags.get("except","").replace(",",";").split(";")} & {"motorcar","motor_vehicle","vehicle"}: return
        kind=tags.get("restriction:motorcar",tags.get("restriction:motor_vehicle",tags.get("restriction","")))
        if not kind.startswith(("no_","only_")):
            self.unsupported+=1; return
        via=[r for t,r,k in members if k=="via" and t=="node"]
        frm=[r for t,r,k in members if k=="from" and t=="way"]
        to=[r for t,r,k in members if k=="to" and t=="way"]
        if len(via)!=1 or not frm or not to or any(t!="node" for t,r,k in members if k=="via"):
            self.unsupported+=1; return
        self.pending.append((via[0],frm,to,kind))

    def finish(self):
        for n,frm,to,kind in self.pending:
            if n not in self.edges: continue
            # All arcs leaving the junction plus the reverse of incident arcs
            # (including one-way arrivals, not present in edges[n]).
            outgoing=[e[3] for e in self.edges[n] if self.ways[abs(e[3])-1] in to]
            # Incoming index built once below, including one-way roads.
            if not outgoing and not kind.startswith("only_"): continue
            self.restricted.add(n)
        incoming={n:[] for n in self.restricted}
        if incoming:
            for u,edges in self.edges.items():
                for v,d,s,a in edges:
                    if v in incoming: incoming[v].append(a)
        applied=0
        for n,frm,to,kind in self.pending:
            if n not in incoming: continue
            outgoing=[e[3] for e in self.edges[n] if self.ways[abs(e[3])-1] in to]
            for a in incoming[n]:
                if self.ways[abs(a)-1] not in frm: continue
                choices=outgoing
                if self.ways[abs(a)-1] in to:
                    if kind.endswith("u_turn"): choices=[b for b in choices if b==-a]
                    elif kind.endswith("straight_on"): choices=[b for b in choices if b!=-a]
                if choices or kind.startswith("only_"):
                    table=self.only if kind.startswith("only_") else self.no
                    table.setdefault((n,a),set()).update(choices); applied+=1
        self.restricted={n for n,a in self.only.keys() | self.no.keys()}
        self.pending.clear()
        self.db.commit()
        return applied

    def allowed(self,n,a,b):
        if not a or not b: return True
        key=(n,a)
        return b not in self.no.get(key,()) and (key not in self.only or b in self.only[key])

    def directions(self,parts):
        steps=[]
        previous=None
        name=None; previous_way=None
        for arc,d,seconds in parts:
            if not arc or d<0.001: continue
            i=abs(arc)-1
            u,v,*_=self.segments[i]
            if arc<0: u,v=v,u
            p,q=self.points[u],self.points[v]
            heading=(q[0]-p[0],q[1]-p[1])
            road=self.names[i]
            angle=0 if previous is None else math.degrees(math.atan2(previous[0]*heading[1]-previous[1]*heading[0],previous[0]*heading[0]+previous[1]*heading[1]))
            if previous is None: action="Start on"
            elif abs(angle)>=150: action="Make U-turn onto"
            elif road==name and (self.ways[i]==previous_way or abs(angle)<45): action=None
            elif abs(angle)<25: action="Continue onto"
            elif angle>0: action="Turn left onto"
            else: action="Turn right onto"
            if action: steps.append([action+" "+road,0.,0.])
            steps[-1][1]+=d; steps[-1][2]+=seconds
            name=road; previous=heading; previous_way=self.ways[i]
        steps.append(["Arrive at destination",0.,0.])
        return steps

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
        def options(u,v,d,f,b,t,depart,index):
            result=[]
            if t==0: result.append((u,(0.,0.),0))
            if t==1: result.append((v,(0.,0.),0))
            if depart:
                if f and t<1: result.append((v,part(d,f,1-t),index+1))
                if b and t>0: result.append((u,part(d,b,t),-index-1))
            else:
                if f and t>0: result.append((u,part(d,f,t),index+1))
                if b and t<1: result.append((v,part(d,b,1-t),-index-1))
            return result
        goal={}
        for n,p,arc in options(eu,ev,ed,ef,eb,et,False,ei):
            goal.setdefault(n,[]).append((p,arc))
        def heuristic(n):
            return min(math.dist(self.xyz[n],self.xyz[g])/(160/3.6 if k else 1)+min(p[k] for p,_ in opts)
                       for g,opts in goal.items())
        heap=[]; costs={}; prev={}
        def push(n,p,parent,arc,leg):
            state=(n,arc if n in self.restricted else 0)
            if state not in costs or p[k]<costs[state][k]:
                costs[state]=p; prev[state]=(parent,arc,leg)
                heapq.heappush(heap,(p[k]+heuristic(n),p[k],state))
        for n,p,arc in options(su,sv,sd,sf,sb,st,True,si): push(n,p,None,arc,p)
        best=None; last=None; final_leg=None
        if si==ei:
            if st==et: best=(0.,0.); final_leg=(0,0.,0.)
            elif et>st and sf: best=part(sd,sf,et-st); final_leg=(si+1,*best)
            elif st>et and sb: best=part(sd,sb,st-et); final_leg=(-si-1,*best)
        visited=0
        while heap:
            estimate,g,state=heapq.heappop(heap)
            if best is not None and estimate>=best[k]: break
            p=costs[state]
            if g!=p[k]: continue
            n,arrival=state
            visited+=1
            if visited%512==0 and cancelled and cancelled():
                raise ValueError("route cancelled")
            for z,arc in goal.get(n,()):
                if not self.allowed(n,arrival,arc): continue
                candidate=(p[0]+z[0],p[1]+z[1])
                if best is None or candidate[k]<best[k]:
                    best,last=candidate,state; final_leg=(arc,*z)
            for v,d,s,arc in self.edges[n]:
                if self.allowed(n,arrival,arc):
                    push(v,(p[0]+d,p[1]+s),state,arc,(d,s))
        if best is None:
            raise ValueError("no connected car route")
        points=[ep]; parts=[final_leg]
        while last is not None:
            points.append(self.points[last[0]])
            last,arc,leg=prev[last]
            parts.append((arc,*leg))
        points.append(sp)
        points.reverse(); parts.reverse()
        return Route([p for i,p in enumerate(points) if not i or p!=points[i-1]],*best,self.directions(parts))
