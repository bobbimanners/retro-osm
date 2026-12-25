# RetroMap A2 0.3 (experimental)

Targets an enhanced Apple //e with 128 KiB RAM, ProDOS 8 2.4.x, a
Uthernet-II card (W5100), and a monitor set to monochrome. This is
source code for the LLVM-MOS SDK Apple II target, not a tested disk image.
The //gs SHR backend is a future extension.

## Build and run

1. Install the LLVM-MOS SDK with its Apple II platform
   (the compiler should be named `mos-apple2-clang`).
2. Edit the plain text `RETROMAP.CFG` sample, not the C header.
   Choose the card slot, DHCP or static IPv4, MAC, server host and port,
   and initial centre (signed microdegrees) and width (metres).
   For static mode an unused IPv4 and subnet mask are required;
   gateway and DNS are needed for off-subnet access and DNS respectively.
   Copy as a ProDOS TXT file under the current ProDOS prefix (normally
   alongside RETROMAP.SYSTEM). CR, LF and CRLF text accepted, up to
   1023 bytes. Edit the file without rebuilding the program.
   Keys are lowercase; blank lines and # comments are accepted.
3. Run `make` in this directory. The expected output is
   `RETROMAP.SYSTEM` and a linker map (`retromap.map`).
4. **Check the linker map:** `screens` must start at $4000 and
   occupy $4000-$69FF in main RAM, with shadow_low at $0800-$1DFF. The program checks the address
   before drawing and returns safely if the layout differs.
   Code, other globals and the stack must not overlap these pages.
   The supplemental linker script dhgr.ld fixes the graphics section
   at $4000 and asserts its size. Selected non-inline functions
   occupy .hightext beginning at $6A00, after ordinary BSS and graphics. The
   raw SYS may include padding for the gap, but startup remains at
   $2000. Uses the SDK c_writeable and c_readonly region aliases.
   The .lowscratch section at $1E00-$1FFF holds initialized-at-runtime
   row offsets and the reply header; it is not included in the SYS load image.
   Check ordinary BSS ends before $4000 and .noinit ends by $AF00
   (the SDK software stack still occupies $AF00-$BEFF).
5. Copy the executable to a ProDOS volume as a SYS ($FF) file and
   launch it as a system program.

Start the version 0.12 server on your modern machine first:

    python3 mapserver.py --demo --bind 0.0.0.0

or

    python3 mapserver.py gta.osm.pbf --bind 0.0.0.0

The existing X11 client remains compatible. Use a trusted LAN; this
is unauthenticated TCP. The Apple II will show connection/request/
drawing/copying progress on the 40-column text screen.

## Optional experimental routing

Routing and manual directions are enabled by default. Rebuild with:

    make clean
    make A2_ROUTING=1 A2_DIRECTIONS=1

The new directions code has native parser/UI tests, but its linker fit and
behaviour on hardware must still be verified. The memory-fit follow-up
reuses the 256-byte receive buffer for command/status strings and replaces
the 560-byte x lookup with a 56-byte periodic packed table. This saves
604 bytes of static storage before code size changes, without reducing
the network receive size or changing the DHGR framebuffer layout.
A subsequent memory-fit adjustment stores only the 64 repeating scanline
offsets and relocates the 256-byte I/O union into the recovered low
scratch space. The three 64-line bands differ by 40 bytes each; the
framebuffer layout and 512-byte scratch reservation remain unchanged. If it does not fit, build
with A2_DIRECTIONS=0 to retain routing without guidance, or A2_ROUTING=0
for the smaller map/search client.
Start the server with --routing. Use O to record the current map centre,
F or pan to find the destination, D for fastest or S for shortest route.
A result screen shows distance (metres) and estimated time (seconds).
Press a key to see the route as a seven-dot-wide brush with a three-row
vertical footprint, then C to clear. Node-via turn restrictions are computed
by the server; comparative totals remain X11-only. ESC cancels the
network request. See ../README.md for important routing limits.

### Manual turn-by-turn browsing

After calculating a route, press G to show its first instruction on the
40-column text screen. The distance is to the following instruction.
Press Return to centre the DHGR map on that manoeuvre (1,500 m width), or
ESC to return to the previous view. From the map, press [ or ] for the
previous or next turn, then Return to centre it. G starts over; C clears
the route. Only one instruction is fetched and displayed at a time, so
even long routes do not require an in-memory itinerary. This is not
automatic GPS guidance yet.

## Keys

* H/J/K/L or arrow keys: pan by one quarter of the viewport
* + / -: zoom in/out by two
* 1-8: toggle parks, water, paths, rail, local roads, tertiary roads,
  primary/secondary roads and motorways respectively
* B: labels; A: restore all features
* F or /: find a place or address, then 1-5 to select a result
* R or Space: refresh
* ?: help, current centre and scale
* Escape during fetch: cancel; Q or Escape at the map: exit

Feature suppression occurs while decoding; a toggle re-fetches the
display list rather than caching it. Bitmap labels respect the class
toggle. Search is supported; reverse geocoding is not implemented in
the Apple II UI yet. DHCP obtains an address,
subnet mask, gateway and DNS resolver at startup; no lease renewal
during the session. DNS supports unicast IPv4 A answers (not mDNS,
IPv6, or TCP fallback). Numeric IPv4 avoids DNS altogether. Network
setup resets the W5100, so it is not shared with another network stack.
Use a unique MAC for each client; the sample MAC is locally administered.

## Search

Press F (or /) in map mode. Type up to 76 characters, using the left
arrow/backspace to correct mistakes, and Return to submit. Enter the
town/city along with a street if needed. A 40-column screen lists up to
five matches over two rows each; select 1-5, or Escape to return to the
same map. The selected position and recommended map width come from
the server; no floating point is used on the Apple II.

The server must have Nominatim enabled, as with the X11 client. See
the root README for provider configuration and usage policy. The Apple
II command is `A2FIND query\n`, yielding `FOUND n\n` and n lines
of `lat_e6 lon_e6 span label\n` (ASCII labels of at most 78
characters). It shares server caching and rate limiting with FIND.

The search uses existing command/header/receive buffers and a 60-byte
automatic coordinate array, so it does not overwrite the displayed
map or require a new large BSS allocation.

## Rendering and memory

The client draws 560x184 map pixels and reserves the last eight lines
for the credit and width readout. Thin/dotted/dashed/wide white lines
distinguish map features. A 5x7 uppercase font with double-width
pixels renders the footer. Street labels are rotated and rasterized
on the server, then streamed as packed monochrome bitmaps. Pan/zoom projection and placement
are server-side, including DHGR's pixel aspect correction.

Each main/auxiliary HGR bank supplies alternating groups of seven
horizontal bits. Main DHGR page 2 ($4000-$5FFF) is reserved as part of
the C application's reserved memory. Auxiliary pixels are rendered to an 8 KiB split shadow: $0800-$1DFF
and $6000-$69FF main. The 512-byte $1E00-$1FFF region houses runtime scratch. Run as a standalone SYS program; low scratch is
not appropriate with resident software using these pages. A small assembly routine copies it
to auxiliary page 2 with RAMWRT AUX / RAMRD MAIN, interrupts
temporarily disabled, and restores main writes before returning.
C code and the stack are never accessed with the write bank switched.
Using page 2, 80STORE is off. The program uses 40-column text page 1
while rendering and switches to full-screen DHGR only on success.

The new server profile targets a 32768-byte budget, preserving entire
major-road classes (an over-budget motorway layer gives a clear error,
not silently severed roadways). Same-style/name road fragments are
joined at degree-two endpoints where possible. The application does not
allocate a complete display-list buffer: it streams through a
256-byte buffer, using W5100 socket 0 with 2 KiB TX and RX rings.
The 16 KiB screen/shadow reservation trades memory for simpler and
faster per-pixel rendering. There is no floating point in the client.

## Apple II wire protocol

    A2MAP2 lat_e6 lon_e6 span dx dy zoom\n
    A2OK lat_e6 lon_e6 span length\n<length bytes>

The initial request has dx=dy=zoom=0. Positive dx is east, positive
dy north; signed dx/dy are quarter-screen units (-4..4). Zoom is -1,
0 or +1. The new centre and width are committed only after a valid
complete map. The payload uses END and POLYLINE plus opcode 5,
BITMAP_LABEL: u8 style; little-endian u16 x, y, width; u8 height;
ceil(width/8)*height bytes, each row padded to a byte, MSB first.
The old A2MAP (8 KiB, horizontal TEXT) remains accepted for 0.7.
Server returns ERR on invalid input. A2MAP2 is a 560x184 DHGR viewport.

Directions use TURN id index (zero-based) and receive
TURN index count latitude_e6 longitude_e6 metres seconds followed by
a separate ASCII instruction line of at most 80 characters. Both lines
fit the existing 128-byte receive-header buffer.

## Source layout

* retromap.c: UI, viewport request, receive buffer, display/keyboard switches
* w5100.c: hardware TCP and UDP (DHCP and DNS); no IP65 dependency
* config.c / configio.s: config parser and ProDOS MLI file I/O
* mapcore.c: wire decoder, line and font renderer, DHGR pixel mapping
* auxcopy.s: only the auxiliary memory transfer

The protocol and renderer are intentionally separate from the TCP
driver. An SHR port can reuse the network/UI and display-list parser,
add a 320x200 colour backend and a server profile/viewport variant.

Run `make test` here with a native C compiler to check pixel
addressing and wire decoding. The top-level `make test` also tests
the server and the new A2MAP2 exchange. Native tests also cover the search text UI with mocked keyboard and
fragmented server responses, plus
config parsing, DHCP packet fields, DNS compressed-name bounds, bitmap
labels and major-road continuity. These tests do not emulate
the W5100, Apple II soft switches, ProDOS loading or the actual 6502
binary/linker. Those are the next validation steps on real hardware.

## RetroView A2

The same directory now builds the 3D viewer alongside RetroMap. See
[RETROVIEW.md](RETROVIEW.md) for build, configuration and controls.
