#define UI_TEST 1
#include "retroview.c"
#include <assert.h>
#include <stdio.h>
const char *net_error,*net_phase;
uint8_t net_sr,net_ir,config_stage;
static uint8_t reply[1200],sent[128];
static size_t len,pos;
static unsigned copied,reads,opens;
static const char *keys;
static uint16_t max_chunk=17;
static unsigned in_graphics,monitor,copies_at_start,cancel_on_graphics;
static int pixel(unsigned x,unsigned y);
void test_switch(uint16_t a)
{
    IO(a)=0;
    if(a==0xc050) {
        in_graphics=1;
        if(cancel_on_graphics)IO(0xc000)=0x9b;
    }
    if(a==0xc051)in_graphics=0;
}
uint8_t test_key(void) { assert(keys && *keys);return (uint8_t)*keys++; }
uint8_t config_read(void) { return 0; }
void copy_aux(void)
{
    if(monitor) {
        unsigned stage=copied-copies_at_start;
        assert(stage<4);
        assert(in_graphics==(stage!=0));
        if(stage==0) { assert(!pixel(0,0)&&!pixel(7,0)); }
        else {
            unsigned row=stage==1?63:stage==2?127:129;
            assert(pixel(0,row)&&pixel(7,row));
            if(row<129)assert(!pixel(0,row+1)&&!pixel(7,row+1));
        }
    }
    copied++;
}
int net_init(void) { return 1; }
int net_open(void) { pos=0;reads=0;opens++;net_error=0;return 1; }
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
static void search_reply(const char *r,const char *k)
{
    len=strlen(r);assert(len<sizeof reply);memcpy(reply,r,len);keys=k;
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
    assert(copied==6&&in_graphics);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 21\n");
    len-=1;forward=100;
    assert(!fetch());assert(longitude==-79579000&&forward==100&&copied==7&&!in_graphics);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 20\n");
    assert(!fetch());assert(copied==7&&!in_graphics);
    prep("A2VIEWOK 43750000 -79578000 156 1 3 3 21\n");
    reply[len-21+2]=255;assert(!fetch());assert(!strcmp(view_error,"INVALID LINE"));
    prep("ERR DEM does not cover the entire adaptive scene\n");
    assert(!fetch()&&!strncmp(view_error,"ERR DEM",7));
    /* Share the existing map search UI; selecting jumps to the location,
     * not the map's suggested zoom. Fragment the actual reply. */
    max_chunk=1;
    forward=100;right=-50;step=50;pitch=15;heading=90;altitude=150;
    search_reply("FOUND 2\n43642560 -79387090 1500 CN TOWER\n43750000 -79580000 100000 GTA\n",
                 "CN TOWRX\b\bER\r9" "1");
    assert(search());assert(!strcmp((char *)sent,"A2FIND CN TOWER\n"));
    assert(latitude==43642560&&longitude==-79387090);
    assert(span==6000&&altitude==150&&heading==90&&pitch==15&&step==50&&quality==16);
    assert(forward==0&&right==0&&copied==8);
    /* A large geocoder suggested span is valid but ignored by the viewer. */
    search_reply("FOUND 1\n43750000 -79580000 10000000 TORONTO\n","TORONTO\r1");
    assert(search()&&span==6000&&latitude==43750000&&longitude==-79580000);
    {
        unsigned before=opens;
        search_reply("","\x1b");assert(!search()&&opens==before);
    }
    search_reply("FOUND 1\n43642560 -79387090 1500 CN TOWER\n","CN\r\x1b");
    assert(!search()&&latitude==43750000&&longitude==-79580000);
    search_reply("FOUND 0\n","NOWHERE\rX");
    assert(!search()&&latitude==43750000);
    search_reply("ERR Search disabled; configure --geocode-cache or --nominatim-url\n","CN\rX");
    assert(!search()&&latitude==43750000);
    search_reply("FOUND 1\n90000000 -79387090 1500 INVALID\n","BAD\rX");
    assert(!search()&&latitude==43750000);
    search_reply("FOUND 2\n43642560 -79387090 1500 CN TOWER\n","BAD\rX");
    assert(!search()&&latitude==43750000);
    /* 130 lines: clear both banks, then show two batches and the
     * final image. Check progress in graphics mode, not just the count. */
    len=(size_t)sprintf((char *)reply,"A2VIEWOK 43750000 -79580000 156 1 130 130 910\n");
    for(i=0;i<130;i++) {
        uint8_t line[]={5,0,0,(uint8_t)i,13,0,(uint8_t)i};
        memcpy(reply+len,line,sizeof line);len+=sizeof line;
    }
    max_chunk=17;
    copies_at_start=copied;monitor=1;
    assert(fetch());monitor=0;
    assert(copied==copies_at_start+4&&in_graphics);
    for(i=0;i<130;i++)assert(pixel(0,i)&&pixel(7,i));
    /* Zero-line reply still clears and switches to graphics. */
    len=(size_t)sprintf((char *)reply,"A2VIEWOK 43750000 -79580000 156 1 0 0 0\n");
    copies_at_start=copied;
    assert(fetch()&&copied==copies_at_start+2&&in_graphics&&!pixel(0,0));
    /* Cancel while drawing: text mode is restored and no camera is committed. */
    prep("A2VIEWOK 43750000 -79579000 156 1 3 3 21\n");
    cancel_on_graphics=1;
    assert(!fetch()&&!in_graphics&&!strcmp(view_error,"CANCELLED")&&longitude==-79580000);
    cancel_on_graphics=0;IO(0xc000)=0;
    puts("A2 progressive redraw, bank synchronization and cancellation OK");
    puts("A2 config, fragmented lines, local Bresenham, bank mapping and errors OK");
    puts("A2VIEW search input, selection, preserved camera, cancellation and errors OK");
    return 0;
}
