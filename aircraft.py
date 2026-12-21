"""Optional OpenSky experimental aircraft overlay (no third-party dependencies)."""
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

STATES_URL="https://opensky-network.org/api/states/all"
TOKEN_URL="https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
MAX_AIRCRAFT=512
PREDICT_LIMIT=60
UNKNOWN_ALT=-99999
R=6378137.0
MAX_LAT=85.05112878


def number(x):
    return isinstance(x,(float,int)) and not isinstance(x,bool) and math.isfinite(x)


def parse_states(data,stats=None):
    """Return timestamp and (lat,lon,track,alt_ft,knots,ground,label,position_age) tuples."""
    if not isinstance(data,dict): raise ValueError("invalid OpenSky response")
    stamp=data.get("time")
    if not number(stamp) or not 0<=stamp<=time.time()+60:
        raise ValueError("invalid OpenSky timestamp")
    states=data.get("states")
    if states is None: states=[]
    if not isinstance(states,list): raise ValueError("invalid OpenSky states")
    if stats is None: stats={}
    stats.update(raw=len(states),malformed=0,coordinates=0,stale=0)
    rows={}
    for s in states:
        if not isinstance(s,list) or len(s)<11:
            stats["malformed"]+=1
            continue
        ident,call,_,pos,_,lon,lat,alt,ground,speed,track=s[:11]
        if not isinstance(ident,str) or not re.fullmatch("[0-9a-fA-F]{6}",ident):
            stats["malformed"]+=1
            continue
        if not number(lat) or not number(lon) or not -MAX_LAT<=lat<=MAX_LAT or not -180<=lon<=180:
            stats["coordinates"]+=1
            continue
        if not number(pos) or not -60<=stamp-pos<=60:
            stats["stale"]+=1
            continue
        label=re.sub(r"[^A-Z0-9-]","",call.upper())[:8] if isinstance(call,str) else ""
        rows[ident.lower()]=(lat,lon,
            round(track)%360 if number(track) else -1,
            round(alt/0.3048) if number(alt) and -3000<=alt<=30000 else UNKNOWN_ALT,
            round(speed/0.514444) if number(speed) and 0<=speed<=1500 else -1,
            int(ground is True),label or ident.upper(),max(0,min(60,round(stamp-pos))))
    stats["valid"]=len(rows)
    return int(stamp),list(rows.values())


def contains(outer,inner):
    return outer and outer[0]<=inner[0] and outer[1]<=inner[1] and outer[2]>=inner[2] and outer[3]>=inner[3]


def area(box):
    return (box[2]-box[0])*(box[3]-box[1])


def expanded_box(box):
    s,w,n,e=box
    dy=max(1,(n-s)*0.75); dx=max(1,(e-w)*0.75)
    y=(s+n)/2; x=(w+e)/2
    padded=(max(-90,y-dy),max(-180,x-dx),min(90,y+dy),min(180,x+dx))
    return padded if area(padded)<=25 else box


class OpenSky:
    """One shared regional snapshot. Fetch in a background thread on demand."""
    def __init__(self,credentials=None,interval=None):
        self.credentials=None
        if credentials:
            with open(credentials,encoding="utf-8") as f:
                c=json.load(f)
            if not isinstance(c,dict) or not all(isinstance(c.get(k),str) and c[k] for k in ("clientId","clientSecret")):
                raise ValueError("expected OpenSky clientId and clientSecret in credentials JSON")
            self.credentials=c
        self.interval=(30 if credentials else 240) if interval is None else interval
        if not (5 if credentials else 10)<=self.interval<=86400:
            raise ValueError("OpenSky polling interval must be 5..86400s authenticated or 10..86400s anonymous")
        self.lock=threading.Lock()
        self.next=0
        self.busy=False
        self.bounds=None
        self.stamp=None
        self.rows=[]
        self.status="Waiting for first snapshot"
        self.token=None
        self.token_expiry=0
        self.remaining=None

    def json_request(self,req):
        with urllib.request.urlopen(req,timeout=12) as response:
            if req.full_url.startswith(STATES_URL):
                try: self.remaining=max(0,int(response.headers.get("X-Rate-Limit-Remaining")))
                except (ValueError,TypeError): self.remaining=None
            raw=response.read(4*1024*1024+1)
            if len(raw)>4*1024*1024: raise ValueError("OpenSky response too large")
            return json.loads(raw)

    def authorization(self):
        if not self.credentials: return {}
        if not self.token or time.monotonic()>=self.token_expiry:
            body=urllib.parse.urlencode({"grant_type":"client_credentials",
                "client_id":self.credentials["clientId"],
                "client_secret":self.credentials["clientSecret"]}).encode("ascii")
            reply=self.json_request(urllib.request.Request(TOKEN_URL,data=body))
            if not isinstance(reply,dict) or not isinstance(reply.get("access_token"),str) or not reply["access_token"]:
                raise ValueError("invalid OpenSky token response")
            self.token=reply["access_token"]
            self.token_expiry=time.monotonic()+max(0,float(reply.get("expires_in",300))-30)
        return {"Authorization":"Bearer "+self.token}

    def fetch(self,bounds):
        status="OK"
        detail=""
        phase="authentication"
        print("Aircraft: querying %.5f %.5f to %.5f %.5f (interval %ds)"%(*bounds,self.interval),flush=True)
        try:
            headers=self.authorization()
            phase="states"
            headers["User-Agent"]="RetroMap/0.19.2"
            query=urllib.parse.urlencode(dict(zip(("lamin","lomin","lamax","lomax"),bounds)))
            stats={}
            stamp,rows=parse_states(self.json_request(urllib.request.Request(STATES_URL+"?"+query,headers=headers)),stats)
            with self.lock:
                self.stamp,self.rows,self.bounds=stamp,rows,bounds
            status="OK: %d/%d regional"%(stats["valid"],stats["raw"])
            if self.remaining is not None: status+=" (%d credits left)"%self.remaining
            detail=("; raw=%(raw)d, valid=%(valid)d, missing/invalid coordinates=%(coordinates)d, "
                    "stale/missing position time=%(stale)d, malformed=%(malformed)d"%stats)
            detail+="; snapshot age=%ds"%max(0,int(time.time())-stamp)
        except urllib.error.HTTPError as e:
            status="OpenSky HTTP %d (%s)"%(e.code,phase)
            if e.code==401: self.token=None
            if e.code==429:
                headers=e.headers or {}
                try: retry=max(0,int(headers.get("X-Rate-Limit-Retry-After-Seconds",headers.get("Retry-After","3600"))))
                except (ValueError,TypeError): retry=3600
                with self.lock: self.next=max(self.next,time.monotonic()+retry)
                status="OpenSky quota exhausted; retry in %ds"%retry
            e.close()
        except (OSError,ValueError,KeyError,TypeError,OverflowError) as e:
            # Do not log token contents or credentials. Only describe the
            # failure stage and exception type; state parser errors are safe.
            status="OpenSky %s failed (%s)"%(phase,type(e).__name__)
            if phase=="states" and isinstance(e,ValueError):
                detail="; "+str(e)[:150]
        finally:
            with self.lock:
                self.status=status
                self.busy=False
            print("Aircraft: "+status+detail,flush=True)

    def snapshot(self,bounds):
        # Each request is <=25 square degrees = one states credit.
        if area(bounds)>25: return -1,[],"Zoom in for aircraft (regional limit)"
        now=time.monotonic()
        with self.lock:
            if not self.busy and now>=self.next:
                box=self.bounds if contains(self.bounds,bounds) else expanded_box(bounds)
                self.next=now+self.interval
                self.busy=True
                self.status="Fetching OpenSky"
                threading.Thread(target=self.fetch,args=(box,),daemon=True).start()
            age=max(0,int(time.time())-self.stamp) if self.stamp is not None else -1
            if contains(self.bounds,bounds) and 0<=age<=min(900,self.interval*2+60):
                return age,self.rows,self.status
            status=self.status
            if self.stamp is not None and status.startswith("OK"):
                status="Waiting for regional refresh" if not contains(self.bounds,bounds) else "Snapshot expired"
            return -1,[],status


class DemoAircraft:
    """Synthetic positions, no network access or API quota."""
    def snapshot(self,bounds):
        s,w,n,e=bounds
        t=time.monotonic()
        lat_c=(s+n)/2
        ry=(n-s)*0.32; rx=(e-w)*0.32
        # A fixed angular rate for this viewport, derived from the ellipse
        # radius and typical aircraft speed; report the actual tangent speed.
        metres=R*math.pi/180
        radius=max(100,metres*max(ry,rx*math.cos(math.radians(lat_c))))
        omega=130/radius
        rows=[]
        for i in range(8):
            phase=t*omega+i*math.pi/4
            lat=lat_c+math.sin(phase)*ry
            north=omega*math.cos(phase)*ry*metres
            east=-omega*math.sin(phase)*rx*metres*math.cos(math.radians(lat))
            rows.append((lat,(w+e)/2+math.cos(phase)*rx,
                         round(math.degrees(math.atan2(east,north)))%360,
                         2500+i*1500,round(math.hypot(east,north)/0.514444),0,"DEMO%02d"%i,0))
        return 0,rows,"Synthetic data"


def compile_aircraft(source,lat,lon,span,w,h,predict=False):
    """Project snapshot into exactly the same viewport as the road compiler."""
    if not (-MAX_LAT<=lat<=MAX_LAT and -180<=lon<=180 and 10<=span<=10000000
            and 16<=w<=4096 and 16<=h<=4096):
        raise ValueError("invalid aircraft viewport")
    scale=span/math.cos(math.radians(lat))/w
    cx=R*math.radians(lon)
    cy=R*math.asinh(math.tan(math.radians(lat)))
    x0,y1=cx-scale*w/2,cy+scale*h/2
    def unproject_y(y):
        return math.degrees(math.atan(math.sinh(max(-math.pi,min(math.pi,y/R)))))
    bounds=(unproject_y(y1-scale*h),max(-180,math.degrees(x0/R)),
            unproject_y(y1),min(180,math.degrees((x0+scale*w)/R)))
    age,rows,status=source.snapshot(bounds)
    points=[]
    for a,b,track,alt,speed,ground,label,pos_age in rows:
        x=round((R*math.radians(b)-x0)/scale)
        y=round((y1-R*math.asinh(math.tan(math.radians(a))))/scale)
        inside=0<=x<w and 0<=y<h
        vx=vy=0
        if predict and not ground and track>=0 and speed>0:
            # True ground track uses north/east; Web Mercator magnifies
            # local distances by sec(latitude). Integer millipixels/second.
            v=speed*0.514444/math.cos(math.radians(a))/scale
            vx=round(1000*v*math.sin(math.radians(track)))
            vy=round(-1000*v*math.cos(math.radians(track)))
        if not inside:
            # AIR2 can include an aircraft whose bounded predicted path
            # enters the viewport. Legacy AIR only sends visible reports.
            if not predict or not (vx or vy): continue
            xend=x+vx*PREDICT_LIMIT/1000
            yend=y+vy*PREDICT_LIMIT/1000
            if max(x,xend)<0 or min(x,xend)>=w or max(y,yend)<0 or min(y,yend)>=h:
                continue
        if predict:
            # Bound integers to the 32-bit client wire domain.
            if max(abs(x),abs(y),abs(vx),abs(vy))>1000000000: continue
            points.append((x,y,track,alt,speed,ground,pos_age,vx,vy,label))
        else:
            points.append((x,y,track,alt,speed,ground,label))
    # Prefer visible airborne targets if the viewport exceeds the limit.
    points.sort(key=lambda r:(r[5],not (0<=r[0]<w and 0<=r[1]<h)))
    if age>=0 and rows and not points:
        status="No targets in view (%d regional); "%len(rows)+status
    if len(points)>MAX_AIRCRAFT:
        points=points[:MAX_AIRCRAFT]
        status+=" (limited)"
    status=status[:95]
    age=min(age,86400)
    fmt="%d %d %d %d %d %d %d %d %d %s\n" if predict else "%d %d %d %d %d %d %s\n"
    return (("%s %d %d %s\n"%("AIR2" if predict else "AIR",len(points),age,status))+
            "".join(fmt%row for row in points)).encode("ascii")
