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
    const uint8_t bad[]={1,5,2,0,0,0,0,0x30,0x02,0,0,0};
    const uint8_t text[]={2,0,0,10,0,1,'A',0};
    gfx_init(); gfx_clear();
    gfx_pixel(0,0,1); gfx_pixel(7,0,1); gfx_pixel(14,1,1);
    assert(screens[8192]==1 && screens[0]==1 && screens[8192+1024+1]==1);
    gfx_pixel(559,191,1);
    assert(screens[0x1fd0+39]==64);
    gfx_clear();
    data=sample; pos=0; size=sizeof sample;
    assert(map_render(size,0x1fe,1));
    assert(screens[8192]==127 && screens[0]==127);
    gfx_clear(); pos=0;
    assert(map_render(size,0,1)); assert(!screens[8192]&&!screens[0]);
    data=bad; pos=0; size=sizeof bad; assert(!map_render(size,0x1fe,1));
    data=sample; pos=0; size=sizeof sample-1; assert(!map_render(size,0x1fe,1));
    gfx_clear(); data=text; pos=0; size=sizeof text; assert(map_render(size,0x1fe,1));
    assert(map_labels==1);
    puts("DHGR pixel mapping, wire decoding, filtering, truncation and labels passed");
    return 0;
}
