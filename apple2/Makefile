MOS_CC = mos-apple2-clang
HOSTCC = cc
CFLAGS = -Oz -flto -Wall -Wextra
A2_ROUTING ?= 1
A2_DIRECTIONS ?= 1
ifeq ($(A2_ROUTING),1)
CFLAGS += -DA2_ROUTING
ifeq ($(A2_DIRECTIONS),1)
CFLAGS += -DA2_DIRECTIONS
endif
endif
LDFLAGS = -Wl,-Map,retromap.map,-T,dhgr.ld

all: RETROMAP.SYSTEM
	mv RETROMAP.SYSTEM RETROMAP.SYSTEM\#FF2000
	cadius replacefile retromap.po /RETROMAP RETROMAP.SYSTEM\#FF2000
	cadius replacefile retromap.po /RETROMAP RETROMAP.CFG\#040000


RETROMAP.SYSTEM: retromap.c w5100.c mapcore.c auxcopy.s config.c configio.s w5100io.s config.h w5100.h mapcore.h dhgr.ld
	$(MOS_CC) $(CFLAGS) $(LDFLAGS) -o $@ retromap.c w5100.c mapcore.c config.c auxcopy.s configio.s w5100io.s
	@echo 'Verify screens symbol is at 0x4000 (program refuses graphics otherwise).'

coretest: coretest.c mapcore.c mapcore.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -DA2_ROUTING -o $@ coretest.c mapcore.c
nettest: nettest.c w5100.c config.c config.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -o $@ nettest.c config.c
searchtest: searchtest.c retromap.c mapcore.c config.c mapcore.h config.h w5100.h
	$(HOSTCC) -std=c99 -O2 -Wall -Wextra -DA2_ROUTING -DA2_DIRECTIONS -o $@ searchtest.c mapcore.c config.c
test: coretest nettest searchtest
	./coretest
	./nettest
	./searchtest
clean:
	rm -f RETROMAP.SYSTEM RETROMAP.SYSTEM.elf retromap.map coretest nettest searchtest
