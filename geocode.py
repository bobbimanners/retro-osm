#!/usr/bin/env python3
"""Offline OSM address, place, street and intersection index for RetroMap."""
import argparse
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import tempfile
import unicodedata

R = 6378137.0
MAX_LAT = 85.05112878
SCHEMA = 2
LIMIT = 5
# No address interpolation: only numbers actually tagged in OSM.
ABBREV = {"street": "st", "avenue": "ave", "road": "rd", "drive": "dr",
          "boulevard": "blvd", "court": "ct", "crescent": "cres",
          "lane": "ln", "highway": "hwy", "parkway": "pkwy",
          "place": "pl", "terrace": "ter", "trail": "trl",
          "north": "n", "south": "s", "east": "e", "west": "w",
          "nord": "n", "sud": "s", "est": "e", "ouest": "w"}
# Additional common forms, including the Canadian "Av". Expand these at
# query time too, so a schema-1 index containing one of them still works.
EXTRA_ABBREV = {"av":"ave", "avn":"ave", "aven":"ave", "boul":"blvd",
                "blv":"blvd", "crt":"ct", "cr":"cres", "crs":"cres",
                "drv":"dr", "terr":"ter", "pky":"pkwy", "pkway":"pkwy"}
ABBREV.update(EXTRA_ABBREV)
TOKEN_VARIANTS = {}
for alternative, canonical in EXTRA_ABBREV.items():
    TOKEN_VARIANTS.setdefault(canonical, []).append(alternative)

NAME_TAGS = ("name", "name:en", "name:fr", "official_name", "alt_name", "short_name", "loc_name")
FEATURE_TAGS = ("nwr/addr:housenumber", "w/addr:interpolation", "nwr/place", "w/ref",
                *("nwr/" + tag for tag in NAME_TAGS))


@lru_cache(maxsize=32768)
def normalize(text):
    text = unicodedata.normalize("NFKD", str(text).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(ABBREV.get(w, w) for w in re.findall(r"[^\W_]+", text))


def wire(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "".join(c for c in " ".join(text.split()) if 32<=ord(c)<127)[:240]


def named(tags, road=False):
    vals = []
    for key in (*NAME_TAGS, *(("ref",) if road else ())):
        for v in str(tags.get(key) or "").split(";"):
            v = " ".join(v.split())
            if v and v not in vals:
                vals.append(v)
    return vals


def project(lat, lon):
    return R * math.radians(lon), R * math.asinh(math.tan(math.radians(lat)))


def unproject(x, y):
    return math.degrees(math.atan(math.sinh(y / R))), math.degrees(x / R)


def project_geom(g):
    import numpy as np
    import shapely as sh
    return sh.transform(g, lambda coords: np.column_stack((
        R * np.radians(coords[:, 0]),
        R * np.arcsinh(np.tan(np.radians(np.clip(coords[:, 1], -MAX_LAT, MAX_LAT)))))))


def feature_stream(source, directory, tags):
    """Filter before export; retain referenced nodes and relation members."""
    if source.suffix.lower() in (".geojsonseq", ".jsonl", ".ndjson", ".geojson", ".json"):
        if source.suffix.lower() in (".geojson", ".json"):
            with source.open(encoding="utf-8") as f:
                doc = json.load(f)
            yield from doc.get("features", [doc])
        else:
            with source.open(encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        yield json.loads(line.strip().lstrip("\x1e"))
        return
    with tempfile.TemporaryDirectory(prefix="geocode-osm-", dir=directory) as d:
        filtered = Path(d) / "filtered.osm.pbf"
        subprocess.run(["osmium", "tags-filter", str(source), *tags, "-o", str(filtered)], check=True)
        proc = subprocess.Popen(["osmium", "export", str(filtered), "-f", "geojsonseq",
                                 "-a", "type,id,way_nodes"], stdout=subprocess.PIPE,
                                text=True, encoding="utf-8")
        try:
            for line in proc.stdout:
                if line.strip():
                    yield json.loads(line.strip().lstrip("\x1e"))
        finally:
            proc.stdout.close()
            if proc.wait():
                raise RuntimeError("osmium export failed")


def geometry(feature):
    import shapely as sh
    from shapely.geometry import shape
    if not feature.get("geometry"):
        return None
    g = shape(feature["geometry"])
    if g.is_empty or not all(math.isfinite(v) for v in g.bounds):
        return None
    g = project_geom(g)
    if not g.is_valid:
        g = sh.make_valid(g)
    return g if not g.is_empty else None


def context_names(tags, parents):
    # Prefer explicit address tags; otherwise only claim polygon containment,
    # never assign a city merely because its centre happens to be nearby.
    values = [tags.get(k) for k in ("addr:suburb", "addr:city", "addr:town", "addr:village",
                                  "addr:county", "addr:state", "addr:province")]
    values.extend(parents)
    out, seen = [], set()
    for v in values:
        if not v:
            continue
        key = normalize(v)
        if key and key not in seen:
            seen.add(key)
            out.append(str(v))
    return out


class AdminIndex:
    def __init__(self, rows):
        from shapely.strtree import STRtree
        self.rows = rows
        self.tree = STRtree([g for _, _, g in rows])

    def names(self, point, exclude="", max_level=13):
        # Most-specific containing polygon first; don't include the object itself.
        found = [self.rows[i] for i in self.tree.query(point, predicate="covered_by")]
        found.sort(key=lambda row: (-row[1], row[2].area, row[0]))
        names = []
        for name, level, geom in found:
            if level < max_level and normalize(name) != normalize(exclude) and name not in names:
                names.append(name)
        return names[:6]


def check_unfiltered(source):
    # Recognize the regional pipeline's derived extracts even when --output
    # points to a different directory from the source. Do not infer that
    # arbitrary user-named PBFs are filtered solely from their name.
    stamp=source.with_name(source.name+".json")
    try:
        rule=json.loads(stamp.read_text()).get("rule",[])
    except (OSError,ValueError,AttributeError):
        rule=[]
    if ((isinstance(rule,list) and rule and rule[0]=="tags-filter") or
        (source.name in ("map.osm.pbf","aero.osm.pbf") and
         (source.parent/"source.osm.pbf").is_file())):
        raise ValueError(f"{source} is a derived filtered extract. "
                         "Use the original source.osm.pbf (or other unfiltered PBF).")


def build_cache(source, dest, replace=False):
    import shapely as sh
    source, dest = Path(source).resolve(), Path(dest).resolve()
    check_unfiltered(source)
    if source == dest:
        raise ValueError("Geocoder cache must not overwrite source")
    if dest.exists() and not replace:
        raise ValueError("Cache exists; use --replace")
    fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    db = None
    try:
        db = sqlite3.connect(tmp)
        db.executescript("""
            PRAGMA journal_mode=DELETE;
            PRAGMA cache_size=-65536;
            CREATE TABLE feature(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, norm TEXT,
                house TEXT, street TEXT, context TEXT, label TEXT, x REAL, y REAL,
                span INTEGER, shape BLOB, nodes BLOB, quality INTEGER NOT NULL DEFAULT 0, source TEXT);
            CREATE VIRTUAL TABLE bounds USING rtree(id,minx,maxx,miny,maxy);
            CREATE TABLE docs(id INTEGER PRIMARY KEY, key TEXT UNIQUE,
                feature_id INTEGER, terms TEXT, context TEXT, house TEXT, extent REAL);
            CREATE VIRTUAL TABLE lookup USING fts5(terms,context,content='docs',
                content_rowid='id',tokenize='unicode61 remove_diacritics 2');
            CREATE TABLE road_alias(alias TEXT,feature_id INTEGER,
                PRIMARY KEY(alias,feature_id)) WITHOUT ROWID;
            CREATE TEMP TABLE address_nodes(osm_id INTEGER, feature_id INTEGER PRIMARY KEY);
            CREATE INDEX address_node_osm ON address_nodes(osm_id);
            CREATE TEMP TABLE interpolation_nodes(osm_id INTEGER PRIMARY KEY);
            PRAGMA user_version=2;
        """)
        admins = []
        print("Geocoder: importing administrative boundaries...", flush=True)
        for obj in feature_stream(source, dest.parent, ("r/boundary=administrative", "w/boundary=administrative")):
            t = obj.get("properties") or {}
            names = named(t)
            if t.get("boundary") != "administrative" or not names:
                continue
            try:
                level = int(t.get("admin_level", 0))
            except (TypeError, ValueError):
                continue
            if not 2 <= level <= 12:
                continue
            g = geometry(obj)
            if g is not None and g.geom_type in ("Polygon", "MultiPolygon"):
                admins.append((names[0], level, g))
        print(f"Geocoder: {len(admins):,} administrative polygons", flush=True)
        admin = AdminIndex(admins)
        count = 0
        address_count = 0
        road_count = 0

        def insert(kind, names, t, g, house="", street="", nodes=None, level=None):
            nonlocal count,address_count,road_count
            point = g.representative_point() if g.geom_type != "LineString" else g.interpolate(.5, normalized=True)
            x, y = point.x, point.y
            lat, _ = unproject(x, y)
            parents = admin.names(point, names[0] if kind in ("admin","place","poi") else "",
                                  level if level is not None else 13)
            ctx = [v for v in context_names(t, parents) if normalize(v)!=normalize(names[0])]
            # Postal codes are searchable without guessing missing ones.
            postal = t.get("addr:postcode", "")
            if postal:
                ctx.append(str(postal))
            name = names[0]
            label = ", ".join([name] + ctx)
            norm = normalize(name)
            terms = " ".join(dict.fromkeys(normalize(v) for v in names))
            context = normalize(" ".join(ctx))
            a,b,c,d = g.bounds
            extent = max(c-a,d-b)*math.cos(math.radians(lat))
            span = int(max(500, min(1000000, extent*1.6)))
            if kind == "road":
                span = max(750,span)
            elif kind == "place":
                span = max(span, {"city":12000,"town":5000,"village":2500,
                                  "suburb":2500,"neighbourhood":1500}.get(t.get("place"),1500))
            # Point records need no WKB; preserve exact mapped address footprints.
            blob = None if g.geom_type == "Point" else sh.to_wkb(g)
            quality = (3 if g.geom_type in ("Polygon","MultiPolygon") else 2) if kind=="address" else 0
            cur = db.execute("INSERT INTO feature(kind,name,norm,house,street,context,label,x,y,span,shape,nodes,quality,source)"
                             " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (kind,name,norm,normalize(house),normalize(street),context,label,x,y,span,blob,nodes,
                              quality,str(t.get("source") or t.get("source:addr") or "")))
            ident = cur.lastrowid
            if kind=="address":
                address_count+=1
                if t.get("@type")=="node" and isinstance(t.get("@id"),int):
                    db.execute("INSERT INTO address_nodes VALUES(?,?)",(t["@id"],ident))
            db.execute("INSERT INTO bounds VALUES(?,?,?,?,?)", (ident,a,c,b,d))
            if kind == "road":
                road_count+=1
                for alias in set(normalize(v) for v in names):
                    if alias:
                        db.execute("INSERT INTO road_alias VALUES(?,?)",(alias,ident))
                # Group street ways for search, not for reverse/intersections.
                # Regional names may lack a municipal polygon, so also group
                # within a coarse cell rather than conflating the whole province.
                area = context + f"|{int(x//20000)}:{int(y//20000)}"
                key = "road|" + norm + "|" + area
            else:
                key = str(ident)
            db.execute("""INSERT INTO docs(key,feature_id,terms,context,house,extent)
                VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                feature_id=excluded.feature_id,terms=excluded.terms,context=excluded.context,
                house=excluded.house,extent=excluded.extent WHERE excluded.extent>docs.extent""",
                (key,ident,terms,context,normalize(house),extent))
            count += 1
            if count % 50000 == 0:
                db.commit()
                print(f"Geocoder: {count:,} indexed features", flush=True)

        for name, level, g in admins:
            insert("admin",[name],{},g,level=level)
        print("Geocoder: importing addresses, roads and named features...", flush=True)
        for obj in feature_stream(source, dest.parent, FEATURE_TAGS):
            t = obj.get("properties") or {}
            # Endpoints of interpolation ways are often older range anchors.
            # Keep them, but distinguish them from independent address records.
            ids = t.get("@way_nodes")
            if t.get("addr:interpolation") and isinstance(ids,list) and len(ids)>=2:
                db.executemany("INSERT OR IGNORE INTO interpolation_nodes VALUES(?)",
                               ((i,) for i in (ids[0],ids[-1]) if isinstance(i,int)))
            road = bool(t.get("highway")) and t.get("highway") not in ("proposed","construction")
            names = named(t, road)
            house = str(t.get("addr:housenumber") or "").strip()
            street = str(t.get("addr:street") or t.get("addr:place") or "").strip()
            if not (house and street) and not names:
                continue
            if t.get("boundary") == "administrative":
                continue
            g = geometry(obj)
            if g is None:
                continue
            polygon = g.geom_type in ("Polygon", "MultiPolygon")
            if house and street and (g.geom_type == "Point" or polygon):
                for number in house.split(";"):
                    number = number.strip()
                    if number:
                        name = f"{number} {street}"
                        insert("address",[name],t,g,number,street)
            if road and names and g.geom_type == "LineString":
                ids = t.get("@way_nodes", [])
                nodes = None
                if isinstance(ids,list) and len(ids)==len(g.coords) and all(isinstance(i,int) for i in ids):
                    nodes = struct.pack("<"+"q"*len(ids),*ids)
                insert("road",names,t,g,street=names[0],nodes=nodes)
            elif names and not road:
                # Search named places/POIs. Avoid duplicating named linear ways
                # as enormous reverse lookup candidates; use a representative point.
                if not polygon and g.geom_type != "Point":
                    g = g.representative_point()
                insert("place" if t.get("place") else "poi",names,t,g)
        db.execute("""UPDATE feature SET quality=1 WHERE id IN
            (SELECT a.feature_id FROM interpolation_nodes i JOIN address_nodes a USING(osm_id))""")
        endpoints=db.execute("SELECT changes()").fetchone()[0]
        db.commit()
        print(f"Geocoder: {address_count:,} explicit address records ({endpoints:,} interpolation endpoints)",flush=True)
        if not address_count:
            print("WARNING: no address records; check that the source is the original unfiltered OSM extract",flush=True)
        elif road_count>=10000 and address_count < road_count/50:
            print(f"WARNING: unusually sparse address data ({address_count:,} addresses / {road_count:,} road ways); "
                  "check whether the source was prefiltered",flush=True)
        print("Geocoder: building full-text index...", flush=True)
        db.execute("INSERT INTO lookup(lookup) VALUES('rebuild')")
        db.execute("INSERT INTO lookup(lookup) VALUES('optimize')")
        db.commit()
        db.close()
        db = None
        if replace:
            os.replace(tmp,dest)
        else:
            os.link(tmp,dest)
        print(f"Geocoder: {count:,} features saved to {dest}", flush=True)
        return count
    finally:
        if db is not None:
            db.close()
        if os.path.exists(tmp):
            os.unlink(tmp)


class OfflineGeocoder:
    def __init__(self, path):
        self.db = sqlite3.connect(Path(path).expanduser().resolve().as_uri()+"?mode=ro",uri=True)
        self.db.row_factory = sqlite3.Row
        try:
            self.schema=self.db.execute("PRAGMA user_version").fetchone()[0]
            if self.schema not in (1,SCHEMA):
                raise ValueError("Wrong offline geocoder schema")
            self.db.execute("SELECT id FROM feature LIMIT 0")
            self.db.execute("SELECT rowid FROM lookup LIMIT 0")
            self.db.execute("PRAGMA cache_size=-16384")
        except Exception:
            self.db.close()
            raise

    def _find(self, words, house=None, kind=None, prefix=False, terms_only=False):
        if not words:
            return []
        def term(w,i):
            suffix="*" if prefix and i==len(words)-1 else ""
            variants=[w]+TOKEN_VARIANTS.get(w,[])
            choices=['"'+v+'"'+suffix for v in variants]
            return "("+ " OR ".join(choices)+")" if len(choices)>1 else choices[0]
        expr = " AND ".join(term(w,i) for i,w in enumerate(words))
        cond, args = ["lookup MATCH ?"], [("terms : ("+expr+")") if terms_only else expr]
        if house is not None:
            cond.append("d.house=? AND f.kind='address'")
            args.append(house)
        elif kind:
            cond.append("f.kind=?")
            args.append(kind)
        else:
            cond.append("f.kind!='address'")
        args.append(" ".join(words))
        return self.db.execute("""SELECT f.*, bm25(lookup,5.,1.) AS rank
            FROM lookup JOIN docs d ON d.id=lookup.rowid
            JOIN feature f ON f.id=d.feature_id WHERE """+" AND ".join(cond)+"""
            ORDER BY CASE WHEN f.norm=? THEN 0 ELSE 1 END,
            CASE f.kind WHEN 'place' THEN 0 WHEN 'road' THEN 1 WHEN 'poi' THEN 2
            WHEN 'admin' THEN 3 ELSE 4 END, """+
            ("f.quality DESC, " if self.schema>=2 else "")+"rank, f.id LIMIT 100",args).fetchall()

    def _results(self, rows, prefix=""):
        results = []
        for row in rows:
            lat,lon = unproject(row["x"],row["y"])
            marker="Interpolation endpoint: " if self.schema>=2 and row["kind"]=="address" and row["quality"]==1 else ""
            label = wire(prefix+marker+row["label"])
            # A node and containing building can carry the same address.
            if any(label==old[3] and abs(lat-old[0])<.0005 and abs(lon-old[1])<.0007 for old in results):
                continue
            results.append([lat,lon,row["span"],label])
            if len(results)==LIMIT:
                break
        return results

    def _road_ways(self, name, locality):
        rows = self.db.execute("""SELECT f.* FROM road_alias a JOIN feature f
            ON a.feature_id=f.id WHERE a.alias=? AND f.nodes IS NOT NULL LIMIT 5001""",(name,)).fetchall()
        if not rows:
            rows = self.db.execute("""SELECT f.* FROM road_alias a JOIN feature f
                ON a.feature_id=f.id WHERE a.alias>=? AND a.alias<? AND f.nodes IS NOT NULL
                LIMIT 5001""",(name+" ",name+"!")).fetchall()
        # Very broad names (e.g. 'Main') need a more specific query.
        if len(rows)>5000:
            return []
        if locality:
            rows = [r for r in rows if set(locality.split())<=set(r["context"].split())]
        return rows

    def intersection(self, query):
        import shapely as sh
        parts = re.split(r"\s*(?:&|@)\s*|\s+(?:and|at|et)\s+",query,maxsplit=1,flags=re.I)
        if len(parts)!=2:
            return []
        second, _, locality = parts[1].partition(",")
        left,right = normalize(parts[0]),normalize(second)
        if not left or not right or left==right:
            return []
        a,b = self._road_ways(left,normalize(locality)),self._road_ways(right,normalize(locality))
        vertices = {}
        for row in a:
            ids = struct.iter_unpack("<q",row["nodes"])
            for (ident,), xy in zip(ids,sh.from_wkb(row["shape"]).coords):
                vertices.setdefault(ident,(xy,row))
        found, seen = [], set()
        for row in b:
            for (ident,) in struct.iter_unpack("<q",row["nodes"]):
                if ident in seen or ident not in vertices:
                    continue
                xy,other = vertices[ident]
                if row["id"]==other["id"] or row["norm"]==other["norm"]:
                    continue
                seen.add(ident)
                lat,lon = unproject(*xy)
                ctx = other["label"][len(other["name"]):]
                label = wire(other["name"]+" & "+row["name"]+ctx)
                if not any(abs(lat-r[0])<.0005 and abs(lon-r[1])<.0007 for r in found):
                    found.append([lat,lon,750,label])
                if len(found)==LIMIT:
                    return found
        return found

    def search(self, query):
        query = " ".join(query.split())
        if not query or len(query.encode("utf-8"))>240:
            raise ValueError("enter a nonempty search of at most 240 bytes")
        intersections = self.intersection(query)
        if intersections:
            return intersections
        words = normalize(query).split()
        # Do not mistake 'Highway 401' or postal codes for house numbers.
        # A leading number is an address; a trailing number is accepted after a street suffix.
        house = None
        if len(words)>1 and re.fullmatch(r"\d+[a-z]?",words[0]):
            house=words[0]
            street_words=words[1:]
        elif len(words)>2 and re.fullmatch(r"\d+[a-z]?",words[-1]) and words[-2] in set(ABBREV.values())-{"hwy"}:
            house=words[-1]
            street_words=words[:-1]
        if house:
            rows=self._find(words,house=house)
            # A matched number and locality are not enough: require the tagged
            # street itself (or its leading words for an abbreviated query).
            def match_street(row):
                street=normalize(row["street"]).split()
                return any(street_words[i:i+len(street)]==street for i in range(len(street_words))) or (
                    len(street_words)<len(street) and street[:len(street_words)]==street_words) or (
                    len(street)>=2 and street_words and street[0]==street_words[0] and
                    set(street_words[1:])<=set(row["context"].split()))
            rows=[row for row in rows if match_street(row)]
            if rows:
                return self._results(rows)
            rows=self._find(street_words,kind="road")
            return self._results(rows,"Street only (address not found): ")
        # Try names alone before a locality-wide full text query. Searching
        # for "Toronto" should not rank every address/road in Toronto.
        rows=self._find(words,terms_only=True)
        if not rows:
            rows=self._find(words)
        if not rows:
            rows=self._find(words,prefix=True,terms_only=True)
        return self._results(rows)

    def _near(self,x,y,radius,kinds):
        params = [x+radius,x-radius,y+radius,y-radius,*kinds]
        return self.db.execute("""SELECT f.* FROM bounds b CROSS JOIN feature f ON f.id=b.id
            WHERE b.minx<=? AND b.maxx>=? AND b.miny<=? AND b.maxy>=?
            AND f.kind IN ("""+",".join("?" for _ in kinds)+")",params)

    def reverse(self,lat,lon):
        import shapely as sh
        from shapely.geometry import Point
        if not (-MAX_LAT<=lat<=MAX_LAT and -180<=lon<=180):
            raise ValueError("invalid coordinates")
        x,y=project(lat,lon)
        pt=Point(x,y)
        scale=math.cos(math.radians(lat))
        # Distances are in ground metres, not raw Web Mercator metres.
        nearest={}
        for row in self._near(x,y,100/scale,("address","road","poi","place")):
            g=sh.from_wkb(row["shape"]) if row["shape"] else Point(row["x"],row["y"])
            contains=g.geom_type in ("Polygon","MultiPolygon") and g.covers(pt)
            dist=g.distance(pt)*scale
            kind=row["kind"]
            if kind=="address" and self.schema>=2 and row["quality"]==1:
                kind="address_endpoint"
            if kind=="poi" and not contains and dist>15:
                continue
            if dist>100:
                continue
            key=(0 if contains else 1,dist,g.area,row["id"])
            if kind not in nearest or key<nearest[kind][0]:
                nearest[kind]=(key,row)
        address=nearest.get("address")
        road=nearest.get("road")
        if address:
            key,row=address
            if key[0]==0:
                return wire(row["label"])
            if key[1]<=35 and (not road or row["street"]==road[1]["norm"] or key[1]<=8):
                return wire("Near "+row["label"]+f" ({round(key[1])} m)")
        endpoint=nearest.get("address_endpoint")
        if endpoint:
            key,row=endpoint
            if key[1]<=35 and (not road or row["street"]==road[1]["norm"] or key[1]<=8):
                return wire("Near interpolation endpoint: "+row["label"]+f" ({round(key[1])} m)")
        if "poi" in nearest:
            key,row=nearest["poi"]
            return wire(row["label"] if key[0]==0 else "Near "+row["label"]+f" ({round(key[1])} m)")
        if not road:
            for row in self._near(x,y,1000/scale,("road",)):
                dist=sh.from_wkb(row["shape"]).distance(pt)*scale
                key=(1,dist,0,row["id"])
                if dist<=1000 and (not road or key<road[0]):
                    road=(key,row)
        if road:
            return wire("Near "+road[1]["label"]+f" ({round(road[0][1])} m)")
        if "place" in nearest:
            key,row=nearest["place"]
            return wire(row["label"] if key[0]==0 else "Near "+row["label"]+f" ({round(key[1])} m)")
        # Containing admin polygons, not the nearest arbitrary city centre.
        admins=[]
        for row in self._near(x,y,0,("admin",)):
            g=sh.from_wkb(row["shape"])
            if g.covers(pt):
                admins.append((g.area,row["label"]))
        return wire(min(admins)[1]) if admins else ""


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",help="Unfiltered OSM PBF/XML or tagged GeoJSON sequence")
    p.add_argument("cache")
    p.add_argument("--replace",action="store_true")
    a=p.parse_args()
    try:
        build_cache(a.source,a.cache,a.replace)
    except (OSError,ValueError,RuntimeError,sqlite3.Error,subprocess.CalledProcessError) as e:
        p.exit(1,f"geocode: {e}\n")


if __name__=="__main__":
    main()
