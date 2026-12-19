#ifndef RETROMAP_MAPCORE_H
#define RETROMAP_MAPCORE_H
#include <stdint.h>
#define SCREEN_W 560
#define SCREEN_H 192
#define MAP_H 184
#define PAGE_BYTES 8192
#define SHADOW_HALF 4096
extern uint8_t screens[PAGE_BYTES+SHADOW_HALF];
extern uint8_t shadow_low[SHADOW_HALF];
extern uint16_t map_lines, map_vertices, map_labels;
void gfx_init(void);
void gfx_clear(void);
void gfx_pixel(uint16_t x,uint8_t y,uint8_t on);
void gfx_text(uint16_t x,uint8_t baseline,const char *s);
int map_render(uint16_t length,uint16_t visible,uint8_t labels);
int stream_get(void);
int abort_requested(void);
#endif
