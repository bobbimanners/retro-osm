#define UI_TEST 1
#include "retroview.c"
#include <assert.h>
#include <stdio.h>
const char *net_error,*net_phase;
uint8_t net_sr,net_ir,config_stage;
static uint8_t reply[200],sent[128];
static size_t len,pos;
static unsigned copied,reads;
static uint16_t max_chunk=17;
uint8_t test_key(void) { return 27; }
uint8_t config_read(void) { return 0; }
void copy_aux(void) { copied++; }
int net_init(void) { return 1; }
int net_open(void) { pos=0;reads=0;return 1; }
int net_send(const uint8_t *p,uint16_t n) {
    assert(n<sizeof sent);memcpy(sent,p,n);sent[n]=0;return 1;
}
uint16_t net_read(uint8_t *p,uint16_t cap) {
    size_t n=len-pos;
    if(n>cap)n=cap;
    if(n>max_chunk)n=max_chunk;
    if(!n) { net_error="TRUNCATED";return 0; }
    memcpy(p,reply+pos,n);pos+=n;reads++;return (uint16_t)n;
}
void net_close(void) {}
static void prep(const char *header_text) {
    /* Three actual lines: horizontal across banks, vertical, diagonal. */
    static const uint8_t lines[]={5,0,0,10,47,0,10,5,50,0,0,50,0,40,5,100,0,20,130,0,50};
    len=strlen(header_text);memcpy(reply,header_text,len);
    memcpy(reply+len,lines,sizeof lines);len+=sizeof lines;
}
static int pixel(unsigned x,unsigned y) {
    unsigned group=x/7,off=((y&7)<<10)+(((y>>3)&7)<<7)+(y>>6)*40+group/2;
    uint8_t b=group&1?screens[off]:off<SHADOW_LOW_BYTES?shadow_low[off]:screens[off+SHADOW_HIGH_BYTES];
    return !!(b&(1<<(x%7)));
}
int main(void)
{
    char config[]="server=192.168.2.10\rmode=dhcp\rspan=6000\rheading=90\raltitude=200\rquality=24\rline_budget=900\rpitch=-5\rstep=50\r";
    unsigned i,pass;
    extern const uint8_t config_filename[];
    assert(config_filename[0]==13 && !memcmp(config_filename+1,"RETROVIEW.CFG",13));
    assert(config_parse(config));assert(cfg.heading==90&&cfg.altitude==200&&cfg.quality==24&&cfg.line_budget==900&&cfg.pitch==-5&&cfg.step==50);
    gfx_init();latitude=43750000;longitude=-79580000;span=6000;heading=90;pitch=15;altitude=150;quality=16;
    for(pass=0;pass<3;pass++) {
        max_chunk=pass==0?1:pass==1?17:256;
        prep("A2VIEWOK 43750000 -79579000 156 1 3 5 21\n");
        forward=100;right=0;
        assert(fetch());assert(forward==0&&right==0&&longitude==-79579000&&ground==156&&dem==1&&drawn==3&&total==5);
        assert(strstr((char *)sent," 6000 90 15 150 100 0 1 16 1200\n"));
        for(i=0;i<=47;i++)assert(pixel(i,10));
        for(i=0;i<=40;i++)assert(pixel(50,i));
        for(i=0;i<=30;i++)assert(pixel(100+i,20+i));
        assert(!pixel(49,10));assert(!pixel(121,21));
    }
    assert(copied==3);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 21\n");
    len-=1;forward=100;
    assert(!fetch());assert(longitude==-79579000&&forward==100&&copied==3);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 20\n");
    assert(!fetch());assert(copied==3);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 21\n");
    reply[len-21+2]=255;assert(!fetch());assert(!strcmp(view_error,"INVALID LINE"));
    prep("ERR DEM does not cover the entire adaptive scene\n");
    assert(!fetch()&&!strncmp(view_error,"ERR DEM",7));
    puts("A2 config, fragmented line stream, local Bresenham, bank mapping, errors OK");
    return 0;
}
