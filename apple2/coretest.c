#include <assert.h>
#include <stdio.h>
#include "mapcore.h"
static const uint8_t *data;
static unsigned pos,size;
int stream_get(void) { return pos<size?data[pos++]:-1; }
int abort_requested(void) { return 0; }
int main(void)
{
    const uint8_t sample[]={1,5,2,0,0,0,0,13,0,0,0,0};
    const uint8_t route[]={1,11,2,0,0,0,0,13,0,0,0,0};
    const uint8_t bad[]={1,5,2,0,0,0,0,0x30,0x02,0,0,0};
    const uint8_t text[]={2,0,0,10,0,1,'A',0};
    const uint8_t bitmap[]={5,5,0,0,0,0,9,0,2,0x80,0x80,0x40,0,0};
    gfx_init(); gfx_clear();
    gfx_pixel(0,0,1); gfx_pixel(7,0,1); gfx_pixel(14,1,1);
    assert(shadow_low[0]==1 && screens[0]==1 && shadow_low[1024+1]==1);
    gfx_pixel(559,191,1);
    assert(screens[0x1fd0+39]==64);
    /* Last low page and first high page; plus last visible byte. */
    gfx_pixel(0,29,1);
    assert(shadow_low[0x1580]==1);
    gfx_pixel(0,37,1);
    gfx_pixel(552,191,1);
    assert(screens[8192]==1 && screens[SHADOW_HIGH_BYTES+0x1fd0+39]==64);
    /* Exercise every visible pixel and both banks, including the relocated split. */
    gfx_clear();
    for(uint16_t y=0;y<192;y++) {
        uint16_t row=(y%8)*1024+((y/8)%8)*128+(y/64)*40;
        for(uint16_t x=0;x<560;x++) {
            uint16_t off=row+x/14;
            uint8_t *p=(x/7)&1 ? screens+off :
                off<SHADOW_LOW_BYTES ? shadow_low+off : screens+PAGE_BYTES+off-SHADOW_LOW_BYTES;
            uint8_t mask=1u<<(x%7);
            gfx_pixel(x,(uint8_t)y,1); assert(*p==mask);
            gfx_pixel(x,(uint8_t)y,0); assert(*p==0);
        }
    }
    gfx_clear();
    for(uint16_t x=0;x<560;x++) gfx_pixel(x,0,1);
    for(uint8_t i=0;i<40;i++) assert(screens[i]==127 && shadow_low[i]==127);
    gfx_clear();
    data=sample; pos=0; size=sizeof sample;
    assert(map_render(size,0x1fe,1));
    assert(shadow_low[0]==127 && screens[0]==127);
    gfx_clear(); pos=0;
    assert(map_render(size,0,1)); assert(!shadow_low[0]&&!screens[0]);
    gfx_clear(); data=route; pos=0; size=sizeof route;
    assert(map_render(size,0,0)); assert(shadow_low[0]==127 && screens[0]==127);
    data=bad; pos=0; size=sizeof bad; assert(!map_render(size,0x1fe,1));
    data=sample; pos=0; size=sizeof sample-1; assert(!map_render(size,0x1fe,1));
    gfx_clear(); data=text; pos=0; size=sizeof text; assert(map_render(size,0x1fe,1));
    assert(map_labels==1);
    gfx_clear(); data=bitmap; pos=0; size=sizeof bitmap;
    assert(map_render(size,0x1fe,1)); assert(map_labels==1);
    assert(shadow_low[0]==1 && screens[0]==2 && shadow_low[1024]==2);
    gfx_clear(); pos=0; assert(map_render(size,0,1)); assert(!shadow_low[0]&&!screens[0]);
    pos=0; assert(!map_render(size-2,0x1fe,1));
    puts("DHGR pixel mapping, wire decoding, filtering, truncation and labels passed");
    return 0;
}
