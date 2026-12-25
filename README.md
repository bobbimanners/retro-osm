# RetroMap 0.22 (hill shading)

A proof-of-principle cartographic compiler and retro map viewer. The Python
server takes geographic OSM data and emits a screen-space binary display list.
The ANSI C client is plain Xlib over POSIX TCP sockets. No GTK, SDL, OpenGL,
HTTP or JSON. All projection, clipping, feature selection and label placement
are server-side.

Components:
- Python map server with OSM data
- X11 map viewer app `retromap`, runs on modern or ancient Linux
- Apple //e map view for ProDOS, using DHGR monochrome mode

<p align="center">
  <img src="Images/screenshot1.png" alt="X11 Screenshot 1" width="30%">
  <img src="Images/screenshot2.png" alt="X11 Screenshot 2" width="30%">
  <img src="Images/screenshot3.png" alt="X11 Screenshot 3" width="30%">
</p>
<p align="center">
  <img src="Images/apple2_screenshot1.jpeg" alt="Apple //e Screenshot 1" width="45%">
  <img src="Images/apple2_screenshot2.jpeg" alt="Apple //e Screenshot 2" width="45%">
</p>

## Preparing a complete regional dataset

On the modern server (not the retro clients), install the preprocessing
tools and Python GIS libraries:

    sudo apt install osmium-tool curl gdal-bin
    python3 -m pip install 'shapely>=2.1' rasterio

Then prepare a province or state with one command:

    ./get_map_data ontario
    ./get_map_data quebec
    ./get_map_data new-york

The short names above are aliases; any Geofabrik subregion path works, e.g.
`./get_map_data north-america/us/vermont` or `./get_map_data europe/monaco`.
The original full PBF is retained so buildings and aeroways are not lost
during map filtering. By default the script prepares these files under
`data/<Geofabrik path>/`:

| File | Purpose |
|---|---|
| source.osm.pbf | Original Geofabrik extract |
| map.osm.pbf | Filtered map, hydrology and routing data |
| aero.osm.pbf | Separate aeroway extract |
| map.sqlite | Map and routing cache |
| map.sqlite.water.sqlite | Water relation/shoreline cache |
| map.sqlite.aero.sqlite | Aeroway cache |
| buildings.sqlite | Building footprints and spatial index |
| geocode.sqlite | Offline address, street, place and intersection search |
| terrain.vrt | Virtual mosaic of local DEM tiles |

Start the server, with optional usual arguments:

    ./run_mapserver data/north-america/canada/ontario --bind 0.0.0.0
    ./run_mapserver data/north-america/us/new-york --nominatim-countries us

The new region-directory form of `run_mapserver` automatically loads the
offline geocoder if present. It does not automatically enable Nominatim
or OpenSky; add your usual options explicitly if wanted.
The original argument-less launcher remains unchanged. The preparation
script also prints the equivalent full server command. Client protocols
and cache formats are unchanged.

To reuse an existing **unfiltered** download or local extract instead:

    ./get_map_data ontario --source ontario-latest.osm.pbf
    ./get_map_data ontario --source gta.osm.pbf --output data/gta

The second example gives a smaller local dataset; it doesn't replace the
province dataset. Existing legacy files in the checkout are not overwritten.
If you already have an Ontario map and sidecars and just want the larger
DEM without reimporting anything, use:

    ./get_map_data ontario --source ontario-latest.osm.pbf --dem-only --output .

Then change the DEM argument in your existing server command to
`--dem terrain.vrt`.
For a map-only machine, add `--no-dem --no-buildings --no-geocode`. To delay the potentially
RAM-intensive SQLite import until server startup, add `--no-cache`.
`mapserver.py --prepare-only` can also build the three map-side caches
without binding a socket, given a map file, `--cache`, and the normal
routing and aeroway arguments.

### Regional DEM storage

The default terrain is Copernicus GLO-30 (a surface model, not bare-earth).
The script uses the original PBF header bounds, expanded by 125 km in
each direction to accommodate large scenes near the regional border.
It looks up the published one-degree tiles in the provider's catalog,
downloads them once into the shared `data/dem-tiles/glo-30/` store and
builds a GDAL VRT. Neighbouring regions reuse the same local source
tiles. The VRT is a small index and can be passed directly to
`mapserver.py --dem`; no province-sized raster is created, and there are
no terrain network requests while the server runs.

For a large province the download may still require many gigabytes and
considerable preprocessing RAM/disk. Use the coarser GLO-90 dataset for
a smaller initial download:

    ./get_map_data quebec --dem-resolution 90

You can change DEM coverage or resolution independently from OSM and the
SQLite caches. For example, build a mosaic covering a specific rectangle
with the normal scene halo, without downloading or rebuilding any OSM:

    ./get_map_data ontario --dem-only --dem-bounds=-80,43.4,-79,44.1 --output data/gta

DEM bounds are west,south,east,north in degrees; `--dem-padding-km 0`
turns off additional padding. Use `--tile-cache /path/to/tiles` to share
or relocate the tile store. Keep tiles in place relative to their VRTs
(or regenerate the VRT after moving them). If a PBF lacks header bounds,
supply `--dem-bounds`. Antimeridian-crossing regions are not supported.
Unpublished tiles (typically open ocean) and actual raster NoData are
left unknown rather than silently made flat; RetroView still reports a
coverage error if a scene needs unknown heights. A larger mosaic fixes
the old one-tile edge problem, not intrinsic gaps in the DEM itself.

By default reruns reuse completed downloads and derived files; interrupted
downloads/builds are not published under the final filename. Use
`--refresh` to fetch a new OSM extract and regenerate its dependent
products. DEM tiles and the catalog are retained independently.
The JSON files alongside the products are provenance stamps used for
incremental rebuilds, not runtime dependencies. Do not run concurrent
preparation jobs targeting the same output directory or tile store;
stop the map server before refreshing an in-use dataset. If the catalog
needs refreshing, remove its local `tileList.txt` before the next run.

## 0.22: shaded relief

Press **Y** to toggle hill shading (enables elevation if it was off); **Z**
still toggles the entire elevation layer. To start with shaded relief:

    ./retromap -h localhost -c 43.75 -79.58 -s 12000 --hillshade

Restart the updated map server using the same DEM and arguments as before.
There is no need to rebuild the OSM cache. The server computes the terrain
normal from neighbouring DEM heights in ground metres, with simulated
northwest sunlight at 45 degrees and 4x vertical exaggeration. A one-cell
halo avoids false shading at viewport edges; missing DEM cells stay blank.

The independent ELEV2 request has the same parameters as ELEV and replies
with `ELEV2 nx ny base step bands flag levels` followed by nx*ny bytes.
Each byte is band*levels+shade (255 is nodata), with seven shade levels
and neutral at level 3. The original ELEV1 protocol is unchanged.
The client uses at most 84 terrain colours, preserves the original neutral
tints, and batches runs by colour with XFillRectangles. No additional
client-side floating point terrain calculations or DEM download are needed.

## 0.21: elevation colours in the X11 map

Use the same local DEM already configured for RetroView (server `--dem`).
The X11 client supports **Z** to toggle an elevation colour background, or
`--elevation` to start with the layer enabled:

    ./retromap -h localhost -c 43.75 -79.58 -s 6000 --elevation

Roads, labels, runways and the other feature layers remain above the
elevation colours; all their existing controls work. No cache rebuild is
needed. The legend gives the elevation-band bounds in metres, band width
and DEM coverage. Greens indicate lower terrain, ochres/browns higher
terrain **within the current viewport**. The scale adjusts to each view
(5m minimum bands, up to 12 bands); identical colours are not necessarily
the same absolute height on different views.

An uncovered area stays the normal map background. If the server has no DEM
or does not support ELEV, the normal map still renders with an error legend.
The diagnostic `--elevation --dump` prints grid dimensions and coverage,
and reports an error exit status on a failed elevation request.

The elevation layer is an independent server request, so existing MAP
profiles, route/aircraft operations, older clients and the Apple II are
unchanged. The raster is resampled to at most 200 x 200 cells (one byte per
cell), nominally one cell per 4x4 screen pixels. Rectangles are joined into
horizontal runs and sent to Xlib in same-colour batches; elevation data is
cached for the current view so layer visibility toggles don't require
re-downloading the raster. Press R to retry a failed request.

Protocol (one TCP connection):

    ELEV latitude longitude horizontal_span_metres pixel_width pixel_height

Server reply `ELEV1 nx ny base step bands flag\n` followed by exactly
nx*ny bytes, row-major north to south, west to east. Pixel indexes 0 through
bands-1 indicate [base+i*step, base+(i+1)*step) metres. 255 indicates no
data. The flag is 1 for a real DEM and 2 for synthetic terrain. Maximum
200x200, 12 bands. Errors return `ERR description\n` as usual.

Test without a local DEM:

    python3 mapserver.py --demo --demo-terrain
    ./retromap --elevation

`python3 test_elevation.py` tests quantization, view alignment, a real
synthetic GeoTIFF (when rasterio is installed) and the headless TCP client.

## 0.20: aeroways and terrain scenery

The X11 client now requests X11A (rotated labels) or X11AL (flat labels),
protocol version 5. Runways, taxiways and apron/helipad outlines have
distinct styles (12, 13 and 14). **N** toggles all aeroways; `--hide n`
starts with them hidden, and `--no-aeroway` selects the preceding X11F
protocol. Old X11/A2 clients still receive their existing wire styles;
the Apple II app is unchanged.

If the main OSM PBF is already filtered, aeroways may have been dropped
before RetroMap ever sees them. In 0.20.1, supply the original complete
PBF, or a separate aeroway-only PBF (including referenced nodes), with
`--aero-source`. For example:

    osmium tags-filter ontario-latest.osm.pbf w/aeroway=runway,taxiway,apron,helipad -o ontario-aero.osm.pbf
    python3 mapserver.py ontario-map.osm.pbf --cache gta.retromap.sqlite --routing --aero-source ontario-aero.osm.pbf

Keep the existing map source, cache and usual server options. Only
the aeroway sidecar is invalidated by changing this separate source
path or file metadata. Do not use osmium's -R for the output extract:
the referenced nodes are needed for geometry.

A second filtered OSM pass imports only aeroways and their nodes, into
`<cache>.aero.sqlite`. The original Ontario geometry and packed routing
cache are not rebuilt. The water shoreline sidecar is refreshed once
(version 2) to preserve water multipolygon relation IDs and inner/outer
roles needed for islands. Existing caches remain readable; a downgrade
may refresh the water sidecar again.

### SCENE protocol (for RetroView 0.2, separate X11 executable)

Install dependencies **on the modern map server only**:

    python3 -m pip install 'shapely>=2.1' rasterio

The standard MAP/routing/aircraft protocols require neither package.
Shapely is needed for SCENE; rasterio only for actual DEM sampling.

For a convenient Toronto area elevation raster, use the Copernicus GLO-30
1-degree tile (43–44 N / 80–79 W):

    tile=Copernicus_DSM_COG_10_N43_00_W080_00_DEM
    curl -fLO "https://copernicus-dem-30m.s3.amazonaws.com/$tile/$tile.tif"

Copernicus DEM is a surface model (~30 m sampling), not bare-earth terrain.
For better terrain use a Canadian DTM from CanElevation or any local
GeoTIFF/VRT with a valid CRS and metre elevation values. The server samples
it bilinearly into a local triangular mesh. No online request is made
during flight. For a larger area, mosaic neighbouring tiles with
`gdalbuildvrt terrain.vrt tile1.tif tile2.tif ...`.

    python3 mapserver.py ontario-latest.osm.pbf --cache EXISTING_CACHE --routing --dem "$tile.tif"

Keep your usual bind, port, routing, geocoder and OpenSky options, and
substitute the existing cache filename **unchanged**. Omit --dem for
flat scenery, or use a synthetic test:

    python3 mapserver.py --demo --demo-terrain

If the DEM has missing coverage anywhere in a requested tile, SCENE returns
an error rather than creating a fictitious cliff. The previous scene remains
loaded. Use a larger DEM or reduce the scenery span.

`SCENE lat lon span grid
` (ASCII, one request per connection) returns
`SCENE1 byte_count
` then little-endian binary:
- u16 grid (4–112 subdivisions along each axis), u16 DEM flag
  (0 flat / 1 actual / 2 synthetic).
- (grid+1)^2 signed i32 centimetre elevation samples, south-to-north
  row-major, west-to-east within row.
- Repeated u16 triangle ID, u8 style, u8 vertex count (3–255),
  vertex pairs u16 east and u16 north (0–65535 normalized tile).
- u16 65535 terminator. The tile is a square in local Mercator-scaled metres.
  Triangle IDs are 2*(row*grid+column)+half, half 0 SW-SE-NE, half 1 SW-NE-NW.

All surface geometry comes from raw geographic feature rings/lines, **not**
the viewport-clipped MAP display list. The server creates width-based
road, railway, runway and taxiway polygons, clips actual water/park
rings (subtracting known water relation holes), then intersects surfaces
with the terrain triangles. Open water boundaries remain narrow outlines;
coastlines and lakes not fully enclosed in the extract cannot safely be
filled. Widths are approximate defaults, not surveyed runway or road widths.
The SCENE limit is 4 MiB and 100,000 overlay pieces. On very dense areas
reduce span or grid resolution. Older clients never request SCENE.

Run tests on the modern host:

    python3 test_map.py
    python3 test_routing.py
    python3 test_aircraft.py
    python3 test_scenery.py

## Quick start (synthetic map)

Version 0.19.2 reports received vs visible targets and upstream fetch/parse
counts, to diagnose empty displays.
Version 0.19.1 adds bounded client-side dead reckoning and adjustable
OpenSky/cache polling for the X11 overlay.
Version 0.19 adds an optional aircraft overlay for X11, independent of road
map rendering. Install aircraft.py alongside the server. Apple II and cache
formats are unchanged.
Version 0.18.2 avoids C99 round() in the X11 route request, validates
coordinates before conversion and logs outgoing ROUTE commands to stderr.
The 0.18.1 server and caches are unchanged.
Version 0.18.1 abbreviates common English road suffixes and directional
suffixes in map labels (e.g. Finch Avenue West becomes Finch Ave W). This
is server-side only; stored names, search and directions are unchanged.
Version 0.18 improves road naming on both clients: the server joins
same-name fragments for label placement, finds nearly straight runs,
tries alternate positions, and repeats major road names on large X11 maps.
The X11 client uses the bold 7x13 core font (falling back to fixed) for map
labels; use `--uppercase` for capital letters. Apple II bitmap labels use
the existing wire format and require no client rebuild. No cache rebuild
is needed. Version 0.17 added position-aware turn-by-turn browsing.
Existing clients work without requesting a route. Install routing.py and
a2font.py alongside mapserver.py. Existing config, search and map commands
are unchanged.

Server needs Python 3.8+ with the standard SQLite R-tree module (normally included).
Client needs GCC, make, Xlib development headers with thread support, and POSIX pthreads.

On current Debian/Ubuntu:

    sudo apt install build-essential libx11-dev osmium-tool
    make
    python3 mapserver.py --demo

In another terminal:

    ./retromap

The synthetic map is centered at 43.75 N, 79.58 W, and is NOT actual Toronto
data. No download is required. Keep the server running in its terminal.

Arrow keys or H/J/K/L pan; +/- zoom by a factor of two; mouse wheel zooms;
left click, middle click or P centres on the mouse pointer; left drag pans on release; T toggles rotated versus
horizontal street labels; R reloads; Q/Escape quits.

## Experimental car route planning

Start the server with the additional flag:

    python3 mapserver.py gta.osm.pbf --routing --cache gta.retromap.sqlite --bind 0.0.0.0

Or test with the synthetic grid:

    python3 mapserver.py --demo --routing

The route graph is built during import, before the listening message. This
adds startup time and RAM consumption proportional to the road network;
start with the GTA rather than all Ontario. No OSRM, external route API,
or additional Python package is used. The optional offline geocoder or
Nominatim can find addresses. If you omit --routing, the map and search work as before.

In the X11 client:

1. Find or pan to your starting point (map centre), then press O.
2. Right-click the destination to set an explicit endpoint (and look up its
   address if a geocoder is configured). Search selection also sets the
   destination; otherwise the current centre is used. M clears the explicit
   destination/marker. The endpoint is retained when the route overview fits.
3. Press D (fastest) or S (shortest), or V to compute both and compare totals
   in the footer (fastest is displayed; D/S choose and calculate again).
4. The client fits the route, shows estimated distance and duration, and
   draws it in purple. Pan/zoom/filter normally. C clears the route.
5. Press G to start the turn-by-turn browser. The map centres on the
   snapped starting point at a 1,500 m width. Use [ and ] to step backward
   and forward; the map recentres on each manoeuvre, preserving subsequent
   manual zoom changes. The footer and stdout show the current instruction
   and distance to the next instruction. G restarts at the first step.
   C clears the route and guidance. The browser fetches one step at a time
   (no 256-step limit). This is manual route browsing, not live GPS guidance.

Route calculations use the existing cancellable worker. A new map/search
request supersedes a calculation in progress. O records the current centre;
search can take you to either endpoint without losing the recorded origin.
For an Apple II route-enabled build see apple2/README.md. It gets the same
server-side turn rules and a wider monochrome route, plus a paged manual
directions browser. Comparative totals are X11-only.

### Persistent map cache

The optional --cache argument saves the cartographic features, routing
vertices/edges, turn rules and both spatial R-tree indexes in a local
SQLite database. The first import creates it after parsing the extract.
Later starts use the saved structures instead of re-reading the PBF
or rebuilding the indexes. Version 0.14 queries the cached geometry
and R-tree directly from disk, decoding only visible features that
pass zoom-level filtering. Both the main and shoreline caches use
SQLite page caches of approximately 32 MiB each. The routing graph
remains in RAM as packed arrays. The temporary OSM-ID lookup is released
after graph loading. The initial import still requires temporary RAM for
all parsed nodes, geometry and the mutable import graph; after saving the
cache, the importer graph and geometry are released. Without --cache,
geometry remains in RAM. Existing 0.11/0.12/0.14 base and shoreline
caches work unchanged; no base re-import is necessary (0.11 may need
its shoreline sidecar). The cache is invalidated by source path, file size, modification time, routing flag or schema version. It is written
using a temporary sibling file and atomic replacement. Use a dedicated
path with sufficient disk space (the cache can be substantially larger
than the compressed PBF). If the cache becomes corrupt, delete it and
restart. Version 0.12 keeps the 0.11 base cache compatible and builds a separate
shoreline cache named <cache>.water.sqlite on first use. Import/restore timings for the real GTA extract are unmeasured.

Version 0.16 adds an R-tree for each feature class, plus an overview-scale
dimension for water polygons and shoreline fragments. Selective zoom levels
query only the relevant trees; close-up views requesting most feature
classes retain the original 2-D R-tree. Exact water-area/extent filtering
is unchanged. Geometry storage and route indexes are unaffected.

Existing caches are upgraded in place (including the shoreline sidecar)
on first startup, with progress messages, in one SQLite transaction.
This does not reparse the PBF or rebuild the routing graph cache. Allow
extra disk space for the indexes; the original bounds tree is retained
for close-up requests and older server compatibility. Read-only caches
or failed upgrades fall back to the original spatial query. The drawing
order among equal-priority/equal-length features may vary.

Headless test (demo coordinates):

    make mapdump
    ./mapdump --route fastest 43.75 -79.58 43.76 -79.565

The result is ROUTED id metres seconds latitude_e6 longitude_e6 span_metres.
Use the returned centre/width (convert coordinates from microdegrees) and
ID with --route-id ID to inspect the map data. The server holds the last 16
routes in memory; IDs are lost on restart and expire as newer routes arrive.
Use ./mapdump --directions ID for the textual itinerary (up to 256 entries),
or ./mapdump --turn ID INDEX for an individual located step (zero-based).

### Routing protocol

    ROUTE fastest|shortest lat1_e6 lon1_e6 lat2_e6 lon2_e6
    ROUTED id distance_m duration_s centre_lat_e6 centre_lon_e6 span_m

    DIRECTIONS id
    STEPS count
    metres seconds instruction text
    ...

    TURN id index
    TURN index count latitude_e6 longitude_e6 metres seconds
    instruction text

TURN index is zero-based. Count includes the final arrival step. Coordinates
refer to the start of that instruction (snapped origin for the first,
junction for a turn, snapped destination for arrival). Metres and seconds
describe travel until the next instruction, or zero on arrival. The second
line is at most 80 ASCII characters, sized for the Apple II's two text
rows. Legacy DIRECTIONS remains unchanged.

All coordinates and result fields are signed decimal integers (route ID,
distance, duration and span are nonnegative). ERR replies use the normal
single-line format. MAP and A2MAP2 accept an optional final route ID;
when omitted or zero the legacy payload is unchanged. A route-bearing
MAP response is version 4 and a normal A2MAP2 response is A2OK as usual.
The highlighted path is an ordinary POLYLINE, wire style 11, drawn
independently of the base-map feature toggles and budgeted before other
features. Route IDs are not authentication tokens; use a trusted LAN.

### Algorithm and limitations

A* uses directed edges between successive original OSM road nodes.
Version 0.15 stores vertices, segment attributes and signed incidences in
packed arrays, with dense 32-bit vertex indices and compressed sparse
row (CSR) adjacency. It contracts chains on the fly: at a physical
degree-two node with no routing decision, it accumulates the distance and
time to the next junction instead of adding another A* heap entry.
Restricted junctions, their first neighbors (where U-turns may be needed),
and endpoints of the snapped start/end segments are retained. Each
original segment remains available for snapping, geometry, and directions.
The server reports the number of permanent search vertices and the number
of A* states visited per route. No new cache schema or sidecar is required.
Distinct nodes at grade-separated crossings remain distinct even if their
coordinates coincide. Each edge has a ground distance and estimated time
using a posted numeric maxspeed (including mph where specified) or road
class default, with direction-specific values where available. The
straight-line chord distance to a legal goal endpoint, divided by the
maximum allowed modeled speed for fastest mode, is a lower bound.
Endpoints snap to the closest candidate segment within 1 km, including
partial-edge travel respecting its direction. Motorways, roundabouts,
oneway=-1 and basic motor vehicle access tags are handled. Private and
destination-only roads, parking aisles and driveways are excluded.

Supported OSM node-via no_* and only_* restriction relations preserve the
incoming directed segment at restricted junctions. Motor vehicle exceptions
and motorcar-specific restriction values are considered. Turn instructions
are based on road names/refs and segment heading changes (not roundabout
exit counting, lane advice or spoken guidance).

This is an experimental regional route planner, not navigation-quality.
Via-way and conditional restrictions, barriers, timed access, conditional
speed limits, traffic, signals, toll preferences, ferries, road closures,
and vehicle-specific restrictions are not fully evaluated. ETA is free-flow
only. Snapping to the single nearest segment can choose the wrong carriageway
or a disconnected road. Near the extract boundary routes may be missing
or suboptimal. Packed arrays retain every original road vertex and
segment, while the R-tree is queried from disk when using --cache.
On-the-fly contraction still reads the individual segments along a chain
to accumulate costs; equal-cost routes may choose a different valid path.
Real-world routing throughput and RAM savings depend on road topology.

### Slow large map requests

X11 map requests now allow 120 seconds of socket inactivity by default
(previously 10 seconds). Override with `--map-timeout SECONDS` (1–3600).
Panning, zooming and resizing still cancel outdated requests immediately.
The server logs the viewport, compilation time, cancellations and any
send failures. The 4 MiB display-list limit is unchanged.

### Experimental aircraft overlay (X11)

Press **F** to toggle aircraft, or start the X11 client with `--aircraft`.
The server must explicitly enable a data source. To try the display without
Internet access, or without spending any API credits:

    python3 mapserver.py --demo --aircraft-demo
    ./retromap --aircraft -s 60000

Or keep your normal OSM/routing setup and add `--aircraft-demo` to the
server command. Eight synthetic targets move on the map and are labelled
as synthetic data in the status line.

For personal educational experiments using OpenSky Network, consult its
[current terms](https://opensky-network.org/about/terms-of-use) before
enabling the feed. The free REST API is limited to non-profit research
and education; operational applications require a written licence.
RetroMap is not an aviation navigation or air traffic control system.
Do not use this data for flight or other safety-critical decisions.

    python3 mapserver.py ontario.osm.pbf --routing --opensky
    ./retromap --aircraft -s 100000

Anonymous requests default to at most one upstream request per 240 seconds.
For an authenticated account, create an OAuth2 API client on the OpenSky
account page, download its credentials.json, and keep it private on the
server (not in the Git repository or on retro clients):

    python3 mapserver.py ontario.osm.pbf --routing --opensky --opensky-credentials /path/to/credentials.json

Authenticated polling defaults to 30 seconds. `--opensky-interval SECONDS`
can shorten or lengthen this (minimum 10 seconds anonymously, 5 seconds
authenticated, matching OpenSky's timestamp resolution). For intermittent
viewing, e.g. start the server with `--opensky-interval 10` and the X11
client with `--air-poll 1`. The latter is only the LAN cache polling
interval; it does not spend additional upstream credits. There is still
a daily OpenSky quota, so faster rates will exhaust it sooner if left
running. The server reports remaining credits when OpenSky supplies the
header and honours HTTP 429 backoff. A shared regional cache and one background
HTTP thread keep maps responsive; no upstream query occurs until a client
requests aircraft. Multiple clients share the same snapshot and rate
limit. Regional queries are capped at 25 square degrees (one states
credit); zoom in if the map is larger. Panning within the cached region
does not trigger extra upstream calls, and moving outside it may require
waiting for the next scheduled fetch. HTTP 429 honours the provider's
retry interval. See the [REST API documentation](https://openskynetwork.github.io/opensky-api/rest.html)
for current quotas and authentication details.

Aircraft are drawn on top of the existing map pixmap, using ground-track
or a small square for ground/unknown-track targets, callsign (or ICAO
hex ID), barometric altitude in feet and speed in knots. Missing fields
are shown as ?, labels avoid each other, and up to 512 aircraft are
displayed. The status row shows OpenSky attribution, snapshot age and
fetch status in place of rendering statistics while enabled. The client
checks for new data every five seconds by default when idle (adjustable
with `--air-poll SECONDS`, 1-3600), without re-rendering the map.

Dead reckoning updates the overlay once per second, from each aircraft's
last reported position, position-report age, true ground track and
ground speed. Teal symbols and a ~ before the callsign indicate an
estimated position. After 60 seconds from the individual position
report the estimate freezes, becomes grey, and is marked ! (stale).
Ground targets and targets without valid speed or track are not moved.
Blue symbols with no prefix are reported positions. New reports
replace estimates, which can jump when an aircraft turns or changes
speed. Press E to toggle between estimated and reported positions,
or start with `--no-air-predict`. Cached snapshots do not restart the
60-second prediction window. Actual coverage, accuracy and latency
depend on OpenSky; this is a visualization, not a flight aid.

Headless diagnostic:

    ./mapdump -s 100000 --air-dump

The first request may return `AIR2 0 -1 Fetching OpenSky` because upstream
requests are asynchronous. Repeat the diagnostic after the server logs
the completed fetch. The X11 footer shows visible/received targets; the
server logs query bounds, raw and valid state counts, rejected missing
coordinates/timestamps and snapshot age. No credentials are printed.

The independent text command is `AIR lat lon span width height`, with
the same viewport units as MAP. Reply: `AIR count age_seconds status`,
followed by count lines of
`x y track_deg altitude_ft speed_kt ground callsign`. Age -1 indicates no
snapshot, track/speed -1 mean unknown and altitude -99999 means unknown.
The 0.19.1 client requests `AIR2` using the same arguments and response
header format (with AIR2 instead of AIR). Its records add position age in
seconds relative to the snapshot and horizontal/vertical velocities in
millipixels per second:
`x y track_deg altitude_ft speed_kt ground pos_age vx vy callsign`.
Initial positions may be offscreen if the predicted path can enter the
viewport. AIR remains compatible with the 0.19 client. The new client
needs the updated server; Apple II display-list formats are unchanged.

### Client-side feature filtering

All classes are initially visible. Toggle them with the number keys:

| Key | Feature class |
|---|---|
| 1 | Parks/grass/forest |
| 2 | Waterways and water outlines |
| 3 | Footpaths, cycleways and tracks |
| 4 | Railways |
| 5 | Local/residential roads |
| 6 | Tertiary roads |
| 7 | Primary/secondary roads |
| 8 | Motorways/trunk roads |
| 9 | Other service roads (including driveways) |
| 0 | Explicitly tagged parking aisles |
| B | All labels |
| A | Restore every class and labels |
| Space | Redraw for benchmarking |

These controls repaint the already received display list without sending a map
request. Hidden class labels are also skipped on protocol v3. The footer and
terminal show wall-clock milliseconds for clearing, decoding, painting and
drawing the map, including XSync completion of offscreen drawing but excluding the final
window copy, network time and server compilation; visible/total line, vertex and label counts are displayed. Press
Space several times to compare timings. Server LOD still determines which
features exist in the payload. See the thresholds below.
T switches between angled and flat label layouts with a new server request.
Slash (/) opens place/address search; M clears the selected-location marker.

Use --hide 230b to start with water, paths, parking and labels hidden.
In --dump mode, the client prints counts by feature class as well.

Resizing the window requests a new viewport. The bottom line shows lat/lon,
horizontal ground width and received byte count.

## Real Ontario OSM data

With your Geofabrik Ontario PBF and the osmium CLI, start with a GTA extract
rather than loading all of Ontario into the Python process.

    osmium extract -b -80.0,43.4,-79.0,44.1 \
        --strategy complete_ways ontario-latest.osm.pbf -o gta.osm.pbf

Optional: retain only relevant tags (referenced nodes are retained by default).

    osmium tags-filter gta.osm.pbf w/highway w/railway w/waterway \
        w/natural=water w/natural=coastline w/leisure=park w/landuse \
        r/natural=water r/water=lake,reservoir,pond,river,canal,lagoon,oxbow \
        r/waterway=riverbank r/landuse=reservoir r/type=restriction -o gta-map.osm.pbf

Then run:

    python3 mapserver.py gta-map.osm.pbf

Or use gta.osm.pbf if you skipped filtering. The server invokes
`osmium cat INPUT -f osm` to stream XML from PBF. It can instead read
uncompressed, node-first OSM XML directly:

    osmium cat gta.osm.pbf -o gta.osm
    python3 mapserver.py gta.osm

The importer stores the nodes temporarily, resolves way coordinates, filters
by tag, and builds an in-memory SQLite R-tree of feature bounding boxes.
The node table is discarded after import. Subsequent requests don't scan the
PBF. Import progress is displayed every few seconds. Startup time and peak RAM depend on extract size; the full Ontario file
can require substantial temporary RAM. Use --cache for disk-backed geometry on later starts.

For remote access on a trusted LAN, bind the server to a LAN IP or all
interfaces and specify that IP on the client:

    python3 mapserver.py gta-map.osm.pbf --bind 0.0.0.0 --port 8765
    ./retromap -h 192.168.2.10 -p 8765 -c 43.75 -79.58 -s 6000

Replace the example IP with your server's actual IP. The protocol is plaintext,
unauthenticated, and the server handles requests sequentially. Do not expose
this development service to the public Internet.

Other client options:

    -c LAT LON    Center in decimal degrees
    -s METRES     Initial horizontal map width (ground metres at center)
    -g W H        Initial map dimensions in pixels (footer is extra)
    --dump        Request and validate the display list, print its statistics
    --aircraft    Enable aircraft overlay (X11 only; F toggles)
    --air-dump    Request and print an AIR2 aircraft snapshot, then exit
    --air-poll N  Cache polling interval in seconds (default 5)
    --no-air-predict   Start with reported aircraft positions only (E toggles)
    --flat        Request horizontal labels (v3)
    --uppercase   Draw map labels in uppercase (X11 only)
    --legacy      Use the older v2 protocol (or v1 together with --flat)
    --hide KEYS   Hide the listed classes (0-9) and optionally b for labels
    --selftest    Run mask rotation and aircraft prediction unit tests and exit
    --hgr         Request a 280x192 HGR-profile map and print statistics

Use the v0.3 or newer server for feature filtering including service/parking and their
labels. Older clients can still connect using the original X11, X11R, SHR
and HGR profiles. The v0.3 client can connect to a v0.2 server with --legacy
(or a v0.1 server with --legacy --flat); legacy labels cannot be hidden by
individual road class because they carry no style ID.

On older Linux installations, use the system XFree86 headers/libraries:

    make X11INC=-I/usr/X11R6/include X11LIB='-L/usr/X11R6/lib -lX11'

The C code avoids external dependencies other than libc, libm, pthreads and Xlib.
It is written in C89 style with POSIX sockets and snprintf. A real
Slackware 8.1 build has not been tested.

## Offline place/address lookup

The geocoder is an independent SQLite sidecar built from the **unfiltered**
OSM extract, with FTS5 full-text search and an R-tree spatial index. A full
regional `get_map_data` run creates it automatically. For an existing
installation, there is no need to rebuild map, routing, building or DEM data:

    ./get_map_data ontario --source ontario-latest.osm.pbf --geocode-only --output .

Or build the sidecar directly:

    python3 geocode.py ontario-latest.osm.pbf geocode.sqlite

Add `--geocode-cache geocode.sqlite` to the normal server command.
The region-directory launcher automatically enables the database if present.
Use the existing `/` search dialog, right-click reverse lookup, or Apple II
search. The FIND, A2FIND and REVERSE protocols have not changed.

Examples (results depend on the OSM data actually mapped):

    ./mapdump --find "23 Sample St, Toronto"
    ./mapdump --find "Toronto City Hall"
    ./mapdump --find "Finch Avenue West & Highway 27, Toronto"
    ./mapdump --reverse 43.65 -79.38

The database indexes explicitly tagged house numbers and street/place names
from nodes and areas, named roads (including refs and alternative names),
named places and POIs, and valid administrative boundary polygons. Common
English street suffixes (including Av/Ave, Crt/Ct) and cardinal directions
are normalized, accents are ignored in search, and output remains compatible with ASCII retro
clients. Containing administrative polygons and explicit address locality
tags disambiguate duplicate street names. Street intersections require a
shared OSM way-node ID, not simply two lines crossing on a map.

Reverse lookup prioritizes an actual address footprint containing the
cursor, then very nearby mapped address points/footprints (marked "Near"
with distance), then nearby named roads/landmarks or containing boundaries.
An unmatched house number returns a clearly marked street-only result;
numbers are **never interpolated or guessed**, even if an interpolation
way is present. Explicit house-number nodes which are endpoints of an
interpolation way are marked as such, and independent address points or
addressed polygons take priority. This helps where older interpolation
anchors conflict with newer individually mapped addresses. Schema-1
databases remain usable for lookup, but rebuild the geocoder with
`--geocode-only` to acquire the endpoint metadata. Coverage and correctness
are limited by the OSM snapshot,
and incomplete boundary polygons may not supply a locality. A nearby
address is not necessarily the address at the cursor. The initial version
does not implement fuzzy typo correction, unit-level addresses, house-number
ranges, or national postal-address databases.

If every number lookup fails, verify the server's actual `--geocode-cache`
path and check that the database contains address records (use SQLite's
read-only mode to avoid accidentally creating an empty file):

    sqlite3 -readonly geocode.sqlite "SELECT kind,count(*) FROM feature GROUP BY kind;"

The build also reports its explicit address count and warns if no addresses
were imported. Make sure the original **unfiltered** extract was used. The
geocoder refuses known derived regional map/aeroway PBFs, even when the
output directory is different.

The modern host needs Python SQLite with FTS5 and R-tree enabled (normally
included), osmium-tool, and Shapely >= 2.1 (already used for RetroView).
Preprocessing is a separate filtered export and may take significant disk
and RAM on a province-scale extract. The runtime database uses a bounded
SQLite page cache and spatial/text indexes; no complete address index is
loaded into memory. The database is built atomically and independent of
existing cache formats. `--no-geocode` skips it on a regional run.

Without `--nominatim-url`, lookups never contact the Internet. If both
providers are explicitly configured, the local index wins and Nominatim
is used only when the local result is empty (not for a street-only result).
To use only Nominatim, omit `--geocode-cache` when starting mapserver.py.

## Optional online place/address lookup (Nominatim)

Without an offline cache, search is disabled unless the server operator
configures a Nominatim search endpoint explicitly. You can use your own local Nominatim instance
or an appropriate provider. The map data still comes entirely from the
local OSM extract, not Nominatim.

If you personally elect to use the public service, first read and agree to
its usage policy: https://operations.osmfoundation.org/policies/nominatim/.
It is intended for modest, interactive, user-initiated use; no private or
confidential input, autocomplete, bulk lookup or systematic queries. Run a
single proxy instance on a trusted LAN; the operator is responsible for
compliance. Example configuration for the public endpoint:

    python3 mapserver.py gta.osm.pbf --bind 0.0.0.0 \
        --nominatim-url https://nominatim.openstreetmap.org/search \
        --nominatim-countries ca

Use --nominatim-contact to append your contact information to the identifying
RetroMap User-Agent if desired. Omit --nominatim-countries for unrestricted
search; the optional comma-separated country codes restrict results.
Changing the URL switches providers without modifying client code.

Press / in RetroMap. Enter a street address, neighbourhood, business or
landmark, optionally adding a city and province, then press Enter. A visible
"Searching..." message appears while the request is pending. Up/Down selects
a result and Enter jumps to it, or press 1-5 to jump directly. Esc cancels.
The map is centered and approximately zoomed to the result bounds, with a
red crosshair at the result. Press M to remove the marker. Searches use
ASCII in the X11 dialog for compatibility; result names are transliterated
to ASCII for retro clients.

The backend caches successful responses (including no matches) persistently
in ~/.cache/retromap/nominatim.sqlite3. Override with --search-cache PATH.
Repeat lookups use the cache; uncached requests are spaced by at least 1.1
seconds after the preceding request completes. The HTTP request identifies
the application, is bounded in size, times out, and is not retried
automatically. Search results may include addresses in the local cache;
delete the cache to remove them. Do not submit personal/confidential data.
Network lookup runs on the client worker; the server serializes geocoding
requests and may finish an already submitted lookup after client cancellation.

The geocoder can locate places outside the downloaded map bounds; in that
case the map may be empty. It does not fetch map data on demand. No external
request occurs on startup, panning, zooming, or typing search text.

Test a lookup without X11:

    make mapdump
    ./mapdump --find "Toronto City Hall, Ontario"

Search output includes OSM attribution and a suggested viewport width.
The integration tests use a local mock HTTP provider, not the public API.

### Reverse lookup

With the mouse over the displayed map, right-click or press I to request
the nearest mapped address. The address appears in the footer and terminal.
No lookup is triggered by mouse movement, only an explicit action.
The location is calculated from the last displayed viewport, not an
unfinished pan or zoom. Nominatim finds a nearby suitable OSM feature;
it is not guaranteed to be the exact street address at the cursor.

The reverse endpoint is inferred by replacing /search with /reverse in
the configured Nominatim URL. Override with --nominatim-reverse-url if
necessary. Forward and reverse share the same cache and 1.1-second
rate limiter. Coordinates are rounded to five decimal places for caching.
Country filtering applies to forward search only.

Command-line test: ./mapdump --reverse 43.65 -79.38

Wire request: REVERSE latitude longitude followed by LF.
Reply: ADDRESS ASCII display name followed by LF (empty name if none),
or ERR description followed by LF.

### Search wire protocol

On its own TCP connection, send UTF-8 (ASCII is sufficient):

    FIND Toronto City Hall, Ontario

The server replies `FOUND N\n` (0-5 matches), then N lines. Each line is
latitude, longitude, suggested horizontal width in ground metres, and
ASCII display name, separated by literal TAB characters. Lines end in LF.
The server closes the connection after the reply. On failure, it returns
`ERR description\n`. Existing MAP requests and all binary map display-list
versions remain unchanged.

## Protocol

One request per TCP connection. An ASCII, newline-terminated request:

    MAP 43.75000000 -79.58000000 6000 800 578 X11

Fields: command, center latitude, center longitude, ground width in metres
at the center, viewport width, viewport height, and profile (X11, X11R, X11F, X11FL, HGR, SHR). The client defaults to X11F.
No footer pixels are included in the viewport. Y increases down.

Server response: ASCII line `OK V N\n`, followed by exactly N bytes of binary
data; or `ERR description\n`. Version V is 3 for X11F and X11FL, 2 for X11R, 1 otherwise.
Then connection closes. The original X11/HGR/SHR protocols are unchanged.
All multibyte fields are unsigned, little-endian.

| Opcode | Operands | Meaning |
|---|---|---|
| 0 | none | END (must be final byte) |
| 1 | style:u8, count:u8, count × (x:u16,y:u16) | POLYLINE (count 2–255) |
| 2 | x:u16, y:u16, length:u8, length bytes ASCII | TEXT (baseline coordinates) |
| 3 | x:u16, y:u16, angle:u8, length:u8, length bytes ASCII | ROTEXT (center anchor, v2) |
| 4 | style:u8, x:u16, y:u16, angle:u8, length:u8, length bytes ASCII | STYLED_TEXT (v3) |

Style IDs: 1 park, 2 water, 3 path, 4 railway, 5 local road,
6 tertiary road, 7 primary/secondary road, 8 motorway/trunk.
Version 3 adds 9 service roads, 10 parking aisles (highway=service +
service=parking_aisle). They render below local roads and are lower priority.
Version 1/2 clients receive these as style 5 for compatibility.
X11FL uses opcode 4 with zero angle and appropriate placement.
ROTEXT angle is clockwise in screen space, with 256 units per revolution
(0=right, 64=down, 192=up). It costs one extra byte per label. The server
chooses an upright angle and offsets the text to one side of a sufficiently
long visible road segment. Conservative bounding boxes avoid overlap.

Style numbers are semantic: the renderer chooses colors, line widths, etc.
Records are emitted in drawing order, minor features first, labels last.

Each coordinate is clipped inside the requested viewport. HGR uses
exactly the same format and a maximum 8192-byte payload, including END.
X11 and SHR use a maximum 4 MiB payload. The server drops lower priority
features when necessary, filters based on metres per pixel, and removes
duplicate and exactly collinear screen-space vertices. Text is converted
to ASCII and limited to 63 bytes. Basic label collision avoidance is
server-side. The X11 implementation uses XDrawLines and XDrawImageString
into a backing pixmap. For rotated labels it draws the core X font into a
1-bit pixmap, retrieves it with XGetImage, rotates it with inverse-mapped
fixed-point arithmetic, and uses XCreateBitmapFromData and a GC clip mask
to draw only the glyph pixels. Horizontal labels in X11R bypass the bitmap
round trip. A 6502 implementation could decode commands
directly from a TCP stream and implement its own HGR line styles.

## Asynchronous rendering and decluttering (v0.5)

A single pthread handles map requests, forward/reverse searches and drawing
into an unpublished pixmap; the main thread exclusively handles user events
and copies the latest completed pixmap to the window. XInitThreads is called
before XOpenDisplay, and the two threads have independent GCs. A new job
invalidates previous results by generation number, discards queued obsolete
jobs, interrupts the obsolete socket with shutdown(), and cooperatively
checks for cancellation in the decoder. It does not forcibly terminate a
thread during an Xlib call. The server also checks for disconnected clients
while compiling geometry; keep TCP open in both directions until the reply.
A pending Xlib round trip, DNS/connect or already-started HTTP request may
take time to finish. Quit waits for the worker to exit. The previous complete
map remains visible until the new one is ready. Filtering the same viewport
still uses cached display-list bytes, absent an interrupted initial fetch.

The server progressively excludes classes by horizontal ground metres/pixel:

| Class | Visible when m/px is below |
|---|---:|
| Parking aisles | 5 |
| Paths | 7 (HGR: 3) |
| Service roads | 12 |
| Parks | 22 |
| Local streets | 30 |
| Ditches and drains | 3 |
| Streams and creeks | 10 |
| Rivers and canals (centre lines) | 60 |
| Water area outlines | Based on projected area and width |
| Coastline | Always (simplified at wider zooms) |
| Tertiary roads, rail | 100 |
| Primary and secondary roads | 300 |
| Motorways/trunk highways | Always |

In v0.6 water classes are internal to the server; they all emit the same
wire style 2 and respond to the existing client water toggle. At 8 m/px
and above, closed water areas must cover at least 16 screen pixels and
have an effective width (area divided by maximum bounding-box extent) of
at least 1.5 pixels. This retains substantial lakes independently of scale,
while suppressing tiny ponds and long, narrow water polygons. Incomplete
water polygons are drawn only at detailed zoom, because their area is unknown.
At 12 m/px and above, water outlines also receive a 0.9-pixel Douglas-Peucker
simplification and tiny water/park paths shorter than four screen pixels
are suppressed. All filtering is approximate and adjustable in mapserver.py.
Version 0.12 also imports water multipolygon relations. For PBFs, an osmium
tags-filter pass selects water relations and their referenced ways/nodes;
for XML, a separate pass reads the source directly. Outer and inner member
ways are joined by matching OSM node IDs, reversing member directions when
needed. Closed outlines use their actual polygon area; incomplete lake
shorelines use the observed relation extent and a bounding-box proxy to
survive coarse zoom. Missing ways/nodes break chains, never create imaginary
straight-line closures. Tiny islands and short fragments are still filtered.
The separate shoreline cache is created without rebuilding the 0.11 road
graph cache. A clipped regional extract may only supply part of an
international lake's shore; a complete source extract is needed for its full
outline. No filled polygons or nested relation assembly are provided.
Existing client-side feature toggles still work for
features sent by the server. These are deliberately simple thresholds to tune
with real-world maps. At the widest levels only major highways and substantial water outlines remain.

## Testing

    make test

This builds `mapdump` using only libc/libm and runs Python tests for XML
import, clipping (including roads with endpoints outside the view), basic
LOD, HGR budget, TCP framing, malformed input handling and the actual
compiled C decoder.

Manual smoke test without X or OSM:

    python3 mapserver.py --demo
    ./mapdump
    ./mapdump --hgr

Test results at delivery: all nine tests passed, including Nominatim mock
HTTP integration, cached and rate-limited forward/reverse lookups, zoom decluttering, scale-sensitive water filtering and lake retention, disabled search, error
handling and the real compiled C search decoder, including v1/v2/v3 decoding,
service/parking classification, client-side filtering of styled labels and
geometry, server-side angle generation and bitmap rotation at 0, 45, 90, 180
and 270 degrees. C headless code also compiled
with GCC -std=c89 -pedantic. The build environment lacks X11 development headers
and osmium, so graphical compilation/runtime and PBF ingestion remain to be
tested on your machine; the XML importer and network path were exercised.

## Deliberate limitations

- Water multipolygon member ways and node-via turn restrictions supported;
  other multipolygons, nested relations, filled areas, buildings and point
  features are not rendered. Parks and water areas are outlines.
- Simple screen-space feature filtering and exact-collinear simplification,
  not full Douglas–Peucker or topology preservation.
- Nearly straight road-run labels with optional rotation; no curved text or Unicode.
- For rotated X11 labels each nonzero angle causes an XGetImage round trip.
  This has not been benchmarked on a 486; glyph-mask caching could improve it.
- Cooperative background map fetching/rendering; no real-time drag animation.
  Actual X11 thread behaviour and performance need testing on the target.
- Local/regional Web Mercator maps; no antimeridian wrapping or polar maps.
- Optional forward and reverse online geocoding; offline experimental routing. Nothing is
  fetched from public tile servers.
- Apple II DHGR client and server-side viewport support; HGR/SHR profiles
  are also available for experimentation.

OSM data are (c) OpenStreetMap contributors, available under ODbL.
See https://www.openstreetmap.org/copyright. The example synthetic data
are not from OSM.

# RetroView 0.5.1

Standalone C/Xlib geographic scenery viewer for a 486 or modern Unix/Linux.
No OpenGL, toolkit, or Python dependencies on the viewer. Uses the RetroMap
0.25 map server via SCENEB (binary SCENE3 response, adaptive terrain plus buildings). The existing RetroMap X11 and
Apple II clients remain separate programs.

## Build

    make
    ./retroview -h my-map-server -c 43.75 -79.58

For Slackware/XFree86 if needed:

    make X11INC=-I/usr/X11R6/include X11LIB="-L/usr/X11R6/lib -lX11"

## Server setup

0.5.1 is a client-only fix. If the 0.25 map server and building cache
are already installed for 0.5, leave them alone.

For a fresh building-enabled server, apply retromap-0.25.patch to your existing RetroMap 0.24 checkout, and
restart mapserver.py with your existing cache, DEM and other arguments.

    git apply --check retromap-0.25.patch
    git apply retromap-0.25.patch
    make
    python3 -m pip install 'shapely>=2.1' rasterio

No base-map OSM reimport or cache format change. The patch updates the server, adds buildings.py/test_buildings.py, and preserves MAP, SCENE, SCENELOD and SCENEMR requests. RetroMap 0.23's launcher remains compatible.
### Optional building cache

Build a separate SQLite sidecar from your existing OSM PBF (a GTA-only extract
is preferable for a first try). Requires osmium CLI on the modern server,
plus the existing Shapely >=2.1 dependency. This does NOT modify the map,
routing, water or aeroway databases.

    python3 buildings.py gta.osm.pbf gta-buildings.sqlite

Then append this option to your existing mapserver.py command:

    --building-cache gta-buildings.sqlite

An existing destination is protected; specify --replace to regenerate it.
The importer accepts tagged GeoJSON or GeoJSON sequence as an alternative.
It streams OSM building polygons via osmium tags-filter/export, including
multipolygon courtyards. Height is taken from height, then building:levels
(3.2m/storey + 1m), otherwise a conservative estimate based on type.
Building:part geometries and roof shapes are deliberately not modelled yet.

The CN Tower is a built-in approximate low-polygon landmark even with no
building cache. Use a bare-earth DTM rather than a surface model (DSM), if
possible: a DSM contains existing building elevations and can double-count
their height. No collision model, facade textures, or accurate building
roof geometry is provided.

Install the viewer in PATH or in the directory from which you run Retromap.

In Retromap press **X** over any point on the displayed map.
**Shift+X** launches at the active marker, or the displayed map centre if
there is no marker. The same host and TCP port are passed automatically,
and the existing map stays open. Set RETROVIEW to a path to the executable
or a shell wrapper if you want custom viewer options (no shell evaluation
by Retromap).

    RETROVIEW=/home/me/bin/retroview ./retromap -h my-map-server

Use a venv if your distribution requires it. Shapely is used only for
SCENE processing; rasterio is required only for GeoTIFF terrain.

A convenient first Toronto DEM is the Copernicus GLO-30 tile:

    tile=Copernicus_DSM_COG_10_N43_00_W080_00_DEM
    curl -fLO "https://copernicus-dem-30m.s3.amazonaws.com/$tile/$tile.tif"
    python3 mapserver.py ontario-latest.osm.pbf --cache YOUR_EXISTING_CACHE --routing --dem "$tile.tif"

Retain your prior bind, routing, aircraft, port, geocoding and cache options.
Do not rename your original cache. Only an aeroway sidecar and a refreshed
water sidecar are created; base geometry and routing remain untouched.
Use any local elevation GeoTIFF/VRT in metres with known CRS. The Copernicus
raster is a surface model (includes vegetation/building elevation); a
CanElevation bare-earth DTM is an even better choice. No DEM is bundled.
For flight beyond the single tile, use a DEM mosaic (gdalbuildvrt).

Without --dem SCENE remains flat, but rivers and aeroways still work. If a
configured DEM does not cover an entire tile, the server returns an error
rather than inventing heights. The viewer holds the last valid scene. For
a synthetic test without geographic data:

    python3 mapserver.py --demo --demo-terrain
    ./retroview -h localhost

## Options

| Option | Default | Meaning |
|---|---|---|
| -h host | 127.0.0.1 | Map server |
| -p port | 8765 | TCP port |
| -c lat lon | 43.75 -79.58 | Starting camera position |
| -s metres | 50000 | Cached square scene width, 400–200000 m |
| -k quality | 32 | Adaptive terrain density, 4–112; smaller is faster |
| -a metres | 100 | Camera altitude above local ground |
| -y degrees | 0 | Compass heading (0 north) |
| -t degrees | 15 | Downward pitch (-10 to 88) |
| -d metres | 35% of span | Far depth plane |
| -g width height | 640 480 | Initial window |
| -r pixels | 3072 | Virtual resolution, legacy MAP only |
| --centroid-order | off | Restore 0.5-style centroid ordering for comparison |
| --no-buildings | off | Request SCENEMR without buildings, compatible with 0.24 |
| --uniform | off | Use 0.3 uniform terrain + feature LOD, old 12 km/48 defaults |
| --full-detail | off | Use old SCENE request without LOD; old defaults |
| --legacy-map | off | Use old flat MAP protocol instead of SCENE |
| --dump | | Fetch/validate/count without X |
| --selftest | | Headless tests |

Try the following on the 486 first:

    ./retroview -h my-map-server -s 50000 -k 32 -d 20000 -a 900 -t 20

For a regional view (requires a larger DEM mosaic):

    ./retroview -h my-map-server -s 100000 -k 32 -d 40000 -a 1500 -t 15

For finer close-up terrain use -k 48 or -k 64. Adaptive tiles may be as
large as 200 km, with -d at most 40% of -s. Older uniform modes remain
limited to 50 km. DEM must cover all sampled terrain vertices. The true
horizon is not simulated (flat-earth projection, no earth curvature).

### Buildings and landmarks

SCENE3 includes independent explicit 3D object faces after the SCENE2
terrain/overlay stream. No additional GIS dependencies on the viewer.
Building visibility range depends on its height:

| Height | Max ground distance |
|---|---:|
| Under 30 m | 700 m |
| 30–80 m | 3 km |
| 80–150 m | 12 km |
| 150 m and above | 30 km |

The server retains a margin for cache movement and prioritizes candidates
by height divided by distance + 100m. Roofs are flat, walls run down to the
mesh, courtyards are left open. Far footprints are simplified. Ordinary
buildings and landmarks are limited to 150 faces per quality unit (4,800
at -k 32), with additional wire byte and 12,000-face caps. Whole buildings
are dropped when the remaining budget does not fit. B toggles already
loaded objects without a network fetch.

Terrain groups remain sorted by camera centroid depth, preserving all
draped road/water/park ordering. Building faces initially use the same
centroid ordering, then the viewer constrains them to a drawing position
relative to the visible terrain groups. A small 16x16 screen-space index
rejects disjoint projections, and integer polygon intersection tests
reject false bounding-box overlaps. For each overlapping pair, the
terrain plane separates the camera and object, or places them on the same
side. If that test is inconclusive, depth intervals and the object's plane
provide additional constraints. A building above flat terrain no longer
gets overwritten simply because a large triangle's centroid is nearer.
Known hill occluders are retained if constraints conflict.

P switches between plane-aware and old centroid ordering in the running
viewer. --dump reports the number of overlapping pairs, moved object faces,
and incompatible constraints. Back-facing walls are culled in both modes.
This remains a painter algorithm, not a Z-buffer: intersecting or
nonplanar polygons, incompatible terrain order constraints, and
building-vs-building occlusion can still produce artifacts. No server,
wire protocol or cache changes required.

The first landmark is a stylized CN Tower, located near
43.64256, -79.38709 and 553 m high. Its position and proportions are
approximate, and the OSM tower footprint is suppressed to avoid duplication.

### Adaptive terrain

Quadtree squares subdivide according to nearest ground distance from the
cache centre. The target cell width is max(90 m, 0.18 * distance) * 48/k,
rounded down to a dyadic cell size. Fine/coarse edges are stitched by
inserting all neighbouring edge vertices; shared vertex heights prevent
terrain cracks. The server clips roads and other overlays to the exact
quantized triangles. Overlay XY coordinates use each triangle's bounding
rectangle, preserving near-road precision even on a very large tile.
Terrain uses shared 16-bit tile-relative XY and signed centimetre heights.
The viewer interpolates AGL on the same triangle.

Terrain face counts, actual generated mesh at quality 32:

| span | terrain triangles |
|---|---:|
| 12 km | 1848 |
| 50 km | 2744 |
| 100 km | 3192 |
| 200 km | 3640 |

Distant line features wholly outside the detailed centre are simplified
conservatively. Fine/coarse transitions may shift when the cache reloads;
this is not a persistent tiled terrain cache. The 4 MB protocol cap and
100,000 overlay cap still apply. Very wide or dense urban scenes may need
a smaller span or quality.

### Distance-dependent detail

The server queries and clips each feature class to a different radius,
including a small movement margin, before draping onto the terrain.
The viewer then skips polygons beyond their class's ground-distance limit
before projecting them. A long road crossing the boundary is clipped rather
than disappearing because of its midpoint.

| Feature | Ground distance limit |
|---|---:|
| Footpaths | 450 m |
| Parking | 500 m |
| Service roads | 650 m |
| Aprons | 1.2 km |
| Local/residential roads | 1.6 km |
| Taxiways | 1.8 km |
| Secondary roads | 3.5 km |
| Parks | 4.5 km |
| Rail | 5 km |
| Main roads | 8 km |
| Motorways, runways, water areas, terrain | far plane |

Minor streams and drains are additionally limited on the server. The client
uses nearest horizontal face bounds, so a polygon that crosses the cutoff
remains visible. Detail can pop in/out at range boundaries; no texture streaming is implemented. Scenery refreshes
when the camera moves more than 6% of span (350 m maximum) on either axis.
Fast movement while a scene fetch is pending can temporarily outpace local
detail. Small-distance limits are independent of height and far-plane setting.

On a synthetic 100 km road grid with demo terrain, -k 32 and -d 40000:
3,192 terrain triangles, 2,340 overlay faces, 1,026 visible faces.
These are geometry counts on a modern machine, not FPS measurements.

## Controls

| Key | Action |
|---|---|
| W / S | Fly forward/backward horizontally |
| A / D or left/right | Turn |
| Q / E | Strafe |
| Page Up / Down | Climb/descend |
| Up / Down | Look down/up |
| + / - | Speed up/slow down |
| F | Filled / polygon wireframe |
| 1–9, 0 | Feature-class visibility |
| N | Toggle aeroways |
| B | Toggle buildings and landmarks |
| P | Toggle plane-aware / centroid ordering |
| R | Reload |
| H | Help |
| Esc | Quit |

The camera follows the terrain at the chosen AGL. Absolute altitude is
derived from the sampled elevations (in the DEM's vertical datum).
There is no simulated mass, climb dynamics or collision detection.

## Renderer

- Terrain is a stitched adaptive quadtree mesh (or two-triangle uniform grid), with slope-derived flat shading.
- Roads, rails, runways, taxiways, closed aprons, closed parks and water
  are actual filled polygons intersected with the same terrain triangles.
  Roads are draped, not horizontal ribbons floating through hills.
- Complete river/lake rings are clipped as areas even when they extend
  beyond the scenery tile. Known multipolygon island holes are cut out.
  Incomplete shores and coastlines remain approximate narrow strips.
  Water surfaces follow the DEM rather than a separately modelled water
  level. True water heights, nested/ambiguous island topology, missing
  rings and incomplete regional coastlines are not inferred.
- Terrain triangles and their associated overlays are drawn together in
  approximate far-to-near order (centroid depth). Local feature layer order
  is preserved. This is NOT a fully robust depth buffer: steep terrain
  can produce incorrect overlap, bridges and tunnels follow the terrain,
  and tile boundaries may visibly change as a new mesh loads.
- The server handles expensive GIS geometry operations. Client points use
  compact floats; projection/frustum clipping uses doubles.
- XFillPolygon, small palette, backing pixmap, XCopyArea. HUD records
  draw submissions (including terrain), not completed rendering FPS.
- Scenery is fetched in the background using the movement margin described above
  (18% of tile width with --full-detail or --legacy-map). If a fetch fails, the old scene
  remains. Automatic retries are throttled; R retries explicitly.
- There are no buildings, textures, airport labels, flight dynamics or
  individual rail track details.

RetroMap 0.24 understands SCENEMR but not SCENEB; use --no-buildings.
RetroMap 0.23 understands SCENELOD but not SCENEMR; use --uniform to
request the old uniform LOD scene. Still older RetroMap servers do not recognise SCENELOD. Use --full-detail to
request the old SCENE format (with the old 5 km span, 64 grid subdivisions,
28 degree pitch and 24% far-plane defaults). In full-detail mode, an older
server returning "ERR expected MAP" automatically falls back to legacy MAP.
--legacy-map forces that mode. SCENE errors are never silently hidden.

## Tests

    make test
    ./retroview-dump -h my-map-server --dump

The headless target compiles without X11 headers, exercises the same
SCENE/MAP decoder, clipping and LOD tests. The 0.5.1 regression checks the actual projection and draw-order interval for a roof above flat terrain, a roof hidden by a hill, non-overlapping screen polygons, and conflicting constraints. Tested headless with GNU89 compilation, AddressSanitizer/UBSan (leak detection unavailable in this environment), and a 0.25 synthetic SCENE3 round trip. The synthetic SCENEMR server round trips at 50, 100 and 200 km and a real synthetic GeoTIFF DEM were also tested. Mesh topology tests check every shared edge and complete coverage. Building height parsing, cache import from GeoJSON sequence, courtyards, visibility filtering, object budget and SCENE3 round trips also pass. PBF import via osmium CLI and graphical X11 rendering/486 throughput remain to be verified on your machine.
