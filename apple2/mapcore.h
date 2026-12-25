#ifndef RETROMAP_MAPCORE_H
#define RETROMAP_MAPCORE_H
#include <stdint.h>
#define SCREEN_W 560
#define SCREEN_H 192
#define MAP_H 184
#define PAGE_BYTES 8192
#define SHADOW_LOW_BYTES 0x1600
#define SHADOW_HIGH_BYTES (PAGE_BYTES-SHADOW_LOW_BYTES)
#define LOWSCRATCH __attribute__((section(".lowscratch"),used))
extern uint8_t screens[PAGE_BYTES+SHADOW_HIGH_BYTES];
extern uint8_t shadow_low[SHADOW_LOW_BYTES];
extern uint16_t map_lines, map_vertices, map_labels;
void gfx_init(void);
void gfx_clear(void);
void gfx_line(uint16_t x0,uint8_t y0,uint16_t x1,uint8_t y1,uint8_t style);
void gfx_pixel(uint16_t x,uint8_t y,uint8_t on);
void gfx_text(uint16_t x,uint8_t baseline,const char *s);
int map_render(uint16_t length,uint16_t visible,uint8_t labels);
int stream_get(void);
int abort_requested(void);
#endif
