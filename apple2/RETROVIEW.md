# RetroView A2 integrated build

The existing Apple II directory now builds both standalone ProDOS SYS
programs, with the same W5100, config parser/MLI loader, DHGR renderer,
auxiliary transfer and linker layout.

    make                         # both SYS files, update retromap.po
    make programs                # both SYS files, no Cadius
    make RETROMAP.SYSTEM         # map only
    make RETROVIEW.SYSTEM        # 3D viewer only
    make test                    # all four native regression suites

Routing and directions remain enabled by default for RetroMap
(`A2_ROUTING=0` / `A2_DIRECTIONS=0` as before; clean before changing
options). RetroView's build selects A2_VIEWER instead of routing.
Separate linker maps are retromap.map and retroview.map.

The default build retains this repository's Cadius workflow and adds the
viewer to the same retromap.po volume. On first build the two viewer files
are added; subsequent builds replace them. Use make programs to bypass
disk packaging. Set CADIUS, DISK_IMAGE or DISK_VOLUME if needed.

RETROVIEW.CFG#040000 starts with the same network setup as this checkout's
RETROMAP.CFG#040000. Edit it before building the image if necessary.
Manual copy: RETROVIEW.SYSTEM is a ProDOS SYS ($FF), and RETROVIEW.CFG TXT.
RETROMAP.SYSTEM continues reading RETROMAP.CFG, including its previous
span limits and defaults. Config filenames and viewer-only fields are
selected at build time; no duplication of the config reader or network
driver. Do not overwrite the existing RETROMAP.CFG.

The server extension a2view.py and A2VIEW handler are included in this
patch, so no separate previous server patch is needed. Install Pillow in
the map server Python environment if needed; keep your existing DEM,
building cache and other options. Restart the server. The existing W5100
receive fix is retained without changes. Run python3 test_a2view.py -v
for the new server regression tests.

RetroView performs Bresenham line drawing locally; 3D projection and
hidden-line removal remain server-side. No RamWorks required.
W/S move, A/D turn, Q/E strafe, U/J climb/descend, I/K pitch,
+/- change movement increment, B buildings, G terrain grid, R redraw,
F or / find place/address, ? help, X/Esc quit. C cancels pending movement after an error.
The config's line_budget controls the number of projected lines (100–2400);
quality controls scenery density (4–48), span controls tile width (2000–
50000 m), altitude is AGL, and step is movement in metres. The unified host tests are verified; LLVM-MOS link size
and Apple II hardware operation still require validation.

## 0.2: place and address search

Press F or /, enter up to 76 characters, and press Return. Select one
of up to five results with 1–5. Escape cancels without changing the
current view. Selecting a result moves to its latitude/longitude
while retaining the viewer's span, AGL altitude, heading, pitch and
detail settings. Search also works from a scenery error screen.

The viewer and map now share the same A2FIND text UI. Your existing
offline geocoder (--geocode-cache) or explicitly configured Nominatim
provider works unchanged. No server update or reindex is required.

## Progressive redraw

After the server's scene header arrives, RetroView clears both DHGR
banks and switches to graphics mode before drawing the line stream.
Main-bank pixels appear immediately; the auxiliary shadow is copied
every 64 lines, then once at completion with the status display.
Escape still cancels the draw and returns to the text error screen.
