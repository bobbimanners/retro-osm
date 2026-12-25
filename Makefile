CC = gcc
CFLAGS = -O2 -Wall -Wextra
X11INC =
X11LIB = -lX11

all: retromap retroview

retromap: mapclient.c
	$(CC) $(CFLAGS) $(X11INC) -o $@ mapclient.c $(X11LIB) -lm -pthread

# Build and exercise the network protocol without X11 headers/libraries.
mapdump: mapclient.c
	$(CC) $(CFLAGS) -DHEADLESS -o $@ mapclient.c -lm

retroview: retroview.c
	$(CC) $(CFLAGS) $(X11INC) -o $@ retroview.c $(X11LIB) -lm -pthread

retroview-dump: retroview.c
	$(CC) $(CFLAGS) -DHEADLESS -o $@ retroview.c -lm -pthread

test: mapdump retroview-dump
	./retroview-dump --selftest
	python3 test_map.py
	python3 test_routing.py
	python3 test_aircraft.py
	python3 test_elevation.py
	python3 test_get_map_data.py
	python3 test_geocode.py
	$(MAKE) -C apple2 test

clean:
	rm -f retromap mapdump
	rm -f retroview retroview-dump
