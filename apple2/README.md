# RetroMap A2 0.1 (experimental)

Targets an enhanced Apple //e with 128 KiB RAM, ProDOS 8 2.4.x, a
Uthernet-II card (W5100), and a monitor set to monochrome. This is
source code for the LLVM-MOS SDK Apple II target, not a tested disk image.
The //gs SHR backend is a future extension.

## Build and run

1. Install the LLVM-MOS SDK with its Apple II platform
   (the compiler should be named `mos-apple2-clang`).
2. Edit `config.h`: card slot, unused static client IPv4 address,
   subnet mask, server IPv4 address, and port. On the same subnet a
   zero gateway is fine; otherwise set it to the router address.
   Set a unique MAC if using several clients. Optionally edit the
   initial centre in signed integer microdegrees and width in metres.
3. Run `make` in this directory. The expected output is
   `RETROMAP.SYSTEM` and a linker map (`retromap.map`).
4. **Check the linker map:** `screens` must start at $4000 and
   occupy $4000-$7FFF in main RAM. The program checks the address
   before drawing and returns safely if the layout differs.
   Code, other globals and the stack must not overlap these pages.
   The supplemental linker script dhgr.ld fixes the graphics section
   at $4000 and asserts its size. Selected non-inline functions
   occupy .hightext beginning at $8000, before ordinary BSS. The
   raw SYS may include padding for the gap, but startup remains at
   $2000. Uses the SDK c_writeable and c_readonly region aliases.
   Check the map for overlap and ensure BSS/stack stay below ProDOS.
5. Copy the executable to a ProDOS volume as a SYS ($FF) file and
   launch it as a system program.

Start the version 0.7 server on your modern machine first:

    python3 mapserver.py --demo --bind 0.0.0.0

or

    python3 mapserver.py gta.osm.pbf --bind 0.0.0.0

The existing X11 client remains compatible. Use a trusted LAN; this
is unauthenticated TCP. The Apple II will show connection/request/
drawing/copying progress on the 40-column text screen.

## Keys

* H/J/K/L or arrow keys: pan by one quarter of the viewport
* + / -: zoom in/out by two
* 1-8: toggle parks, water, paths, rail, local roads, tertiary roads,
  primary/secondary roads and motorways respectively
* B: labels; A: restore all features
* R or Space: refresh
* ?: help, current centre and scale
* Escape during fetch: cancel; Q or Escape at the map: exit

Feature suppression occurs while decoding; in this first client a
toggle re-fetches the display list rather than caching it. Labels
are not tied to individual feature classes in the v1 wire protocol.
No search/reverse geocoding or DHCP yet. Network setup resets the
W5100, so it is not shared with another network stack.

## Rendering and memory

The client draws 560x184 map pixels and reserves the last eight lines
for the credit and width readout. Thin/dotted/dashed/wide white lines
distinguish map features. A 5x7 uppercase font with double-width
pixels renders horizontal labels. Pan/zoom projection and placement
are server-side, including DHGR's pixel aspect correction.

Each main/auxiliary HGR bank supplies alternating groups of seven
horizontal bits. Main DHGR page 2 ($4000-$5FFF) is reserved as part of
the C application's BSS. Auxiliary pixels are rendered to a second
8 KiB shadow at $6000-$7FFF main. A small assembly routine copies it
to auxiliary page 2 with RAMWRT AUX / RAMRD MAIN, interrupts
temporarily disabled, and restores main writes before returning.
C code and the stack are never accessed with the write bank switched.
Using page 2, 80STORE is off. The program uses 40-column text page 1
while rendering and switches to full-screen DHGR only on success.

The server caps the bytecode at 8192 bytes. The application does not
allocate a complete display-list buffer: it streams through a
256-byte buffer, using W5100 socket 0 with 2 KiB TX and RX rings.
The 16 KiB screen/shadow reservation trades memory for simpler and
faster per-pixel rendering. There is no floating point in the client.

## Apple II wire protocol

    A2MAP lat_e6 lon_e6 span dx dy zoom\n
    A2OK lat_e6 lon_e6 span length\n<length bytes>

The initial request has dx=dy=zoom=0. Positive dx is east, positive
dy north; signed dx/dy are quarter-screen units (-4..4). Zoom is -1,
0 or +1. The new centre and width are committed only after a valid
complete map. The payload uses the existing version 1 binary protocol
(END, POLYLINE, TEXT) with style IDs 1..8. Server returns ERR on
invalid input. A2MAP is specifically a 560x184 DHGR viewport.

## Source layout

* retromap.c: UI, viewport request, receive buffer, display/keyboard switches
* w5100.c: hardware TCP (indirect mode); no IP65 dependency
* mapcore.c: wire decoder, line and font renderer, DHGR pixel mapping
* auxcopy.s: only the auxiliary memory transfer

The protocol and renderer are intentionally separate from the TCP
driver. An SHR port can reuse the network/UI and display-list parser,
add a 320x200 colour backend and a server profile/viewport variant.

Run `make test` here with a native C compiler to check pixel
addressing and wire decoding. The top-level `make test` also tests
the server and the new A2MAP exchange. These tests do not emulate
the W5100, Apple II soft switches, ProDOS loading or the actual 6502
binary/linker. Those are the next validation steps on real hardware.
