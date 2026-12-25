MOS_CC = mos-apple2-clang
HOSTCC = cc
CADIUS ?= cadius
DISK_IMAGE ?= retromap.po
DISK_VOLUME ?= /RETROMAP
CFLAGS = -Oz -flto -Wall -Wextra
A2_ROUTING ?= 1
A2_DIRECTIONS ?= 1
MAP_CFLAGS =
ifeq ($(A2_ROUTING),1)
MAP_CFLAGS += -DA2_ROUTING
ifeq ($(A2_DIRECTIONS),1)
MAP_CFLAGS += -DA2_DIRECTIONS
endif
endif

COMMON_SRC = w5100.c mapcore.c config.c auxcopy.s configio.s w5100io.s
COMMON_DEPS = $(COMMON_SRC) config.h w5100.h mapcore.h dhgr.ld a2search.h

.PHONY: all programs disk test clean
all: disk
programs: RETROMAP.SYSTEM RETROVIEW.SYSTEM

# Preserve this project's existing ProDOS disk packaging. Stage a copy
# so a failed install cannot leave the original image partially updated.
disk: programs
	cp RETROMAP.SYSTEM 'RETROMAP.SYSTEM#FF2000'
	cp RETROVIEW.SYSTEM 'RETROV.SYSTEM#FF2000'
	@set -e; \
	tmp="$(DISK_IMAGE).tmp.$$$$.po"; \
	trap 'rm -f "$$tmp"' 0 1 2 3 15; \
	cp "$(DISK_IMAGE)" "$$tmp"; \
	$(CADIUS) replacefile "$$tmp" "$(DISK_VOLUME)" 'RETROMAP.SYSTEM#FF2000'; \
	$(CADIUS) replacefile "$$tmp" "$(DISK_VOLUME)" 'RETROMAP.CFG#040000'; \
	$(CADIUS) replacefile "$$tmp" "$(DISK_VOLUME)" 'RETROV.SYSTEM#FF2000' || \
	  $(CADIUS) addfile "$$tmp" "$(DISK_VOLUME)" 'RETROV.SYSTEM#FF2000'; \
	$(CADIUS) replacefile "$$tmp" "$(DISK_VOLUME)" 'RETROVIEW.CFG#040000' || \
	  $(CADIUS) addfile "$$tmp" "$(DISK_VOLUME)" 'RETROVIEW.CFG#040000'; \
	mv "$$tmp" "$(DISK_IMAGE)"

RETROMAP.SYSTEM: retromap.c $(COMMON_DEPS) Makefile
	$(MOS_CC) $(CFLAGS) $(MAP_CFLAGS) $(LDFLAGS) -Wl,-Map,retromap.map,-T,dhgr.ld -o $@ retromap.c $(COMMON_SRC)
	@echo 'Verify screens at 0x4000 and shadow_low at 0x0800 in retromap.map.'

RETROVIEW.SYSTEM: retroview.c $(COMMON_DEPS) Makefile
	$(MOS_CC) $(CFLAGS) -DA2_VIEWER $(LDFLAGS) -Wl,-Map,retroview.map,-T,dhgr.ld -o $@ retroview.c $(COMMON_SRC)
	@echo 'Verify screens at 0x4000 and shadow_low at 0x0800 in retroview.map.'

coretest: coretest.c mapcore.c mapcore.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -DA2_ROUTING -o $@ coretest.c mapcore.c
nettest: nettest.c w5100.c config.c config.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -o $@ nettest.c config.c
searchtest: searchtest.c retromap.c mapcore.c config.c mapcore.h config.h w5100.h a2search.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -DA2_ROUTING -DA2_DIRECTIONS -o $@ searchtest.c mapcore.c config.c
viewtest: viewtest.c retroview.c mapcore.c config.c config.h w5100.h mapcore.h a2search.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -Wno-unused-function -DA2_VIEWER -o $@ viewtest.c mapcore.c config.c

test: coretest nettest searchtest viewtest
	./coretest
	./nettest
	./searchtest
	./viewtest
clean:
	rm -f RETROMAP.SYSTEM RETROMAP.SYSTEM.elf retromap.map RETROVIEW.SYSTEM RETROVIEW.SYSTEM.elf retroview.map coretest nettest searchtest viewtest
