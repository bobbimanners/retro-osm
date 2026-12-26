/* RetroView A2 v0.2. ProDOS 8, Enhanced //e, extended 80-col RAM.
 * SDK's ProDOS SYS CRT handles startup/return. No floating point or malloc. */
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "config.h"
#include "w5100.h"
#include "mapcore.h"
#ifdef UI_TEST
static uint8_t test_memory[65536];
#define IO(a) test_memory[(uint16_t)(a)]
extern uint8_t test_key(void);
extern void test_switch(uint16_t a);
#define SW(a) test_switch(a)
#else
#define IO(a) (*(volatile uint8_t *)(uintptr_t)(a))
#define SW(a) (IO(a)=0)
#endif
extern void copy_aux(void);
static int32_t latitude,longitude,span,altitude,heading,pitch,quality,step,ground,line_budget=1200;
static int32_t forward,right;
static uint8_t flags=1,dem;
static int32_t drawn,total;
static uint8_t rx[256];
static char header[128] LOWSCRATCH;
static char command[128];
#define status command
static uint16_t rxpos,rxlen;
static const char *view_error;
static void text_mode(void)
{
    SW(0xc000); SW(0xc002); SW(0xc004); /* 80STORE/RAMRD/RAMWRT off */
    SW(0xc00c); SW(0xc05f); SW(0xc054); SW(0xc051);
}
static void graphics_mode(void)
{
    SW(0xc000); SW(0xc002); SW(0xc004);
    SW(0xc00d); SW(0xc055); SW(0xc057); SW(0xc05e); SW(0xc052); SW(0xc050);
}
static volatile uint8_t *textrow(uint8_t row)
{
    return &IO(0x0400u+((uint16_t)(row&7)<<7)+(uint16_t)(row>>3)*40);
}
static void textline(uint8_t row,const char *p)
{
    volatile uint8_t *out=textrow(row);
    uint8_t i,c;
    for(i=0;i<40;i++) {
        c=*p?(uint8_t)*p++:' ';
        if(c>='a' && c<='z') c-=32;
        if(c<32 || c>126) c='?';
        out[i]=c|0x80;
    }
}
void net_progress(const char *s) { textline(2,s); }
static void textclear(void)
{
    uint8_t i;
    for(i=0;i<24;i++) textline(i,"");
}
static uint8_t key(void)
{
#ifdef UI_TEST
    return test_key();
#else
    uint8_t c;
    do { c=IO(0xc000); } while(!(c&128));
    (void)IO(0xc010);
    c&=127;
    return c>='a' && c<='z'?c-32:c;
#endif
}
int abort_requested(void)
{
    if(IO(0xc000)==0x9b) { (void)IO(0xc010); return 1; }
    return 0;
}
static char *append(char *p,const char *s)
{
    while(*s) *p++=*s++;
    *p=0; return p;
}
static char *number(char *p,int32_t v)
{
    static const uint32_t powers[]={1000000000UL,100000000UL,10000000UL,1000000UL,
                                    100000UL,10000UL,1000UL,100UL,10UL,1UL};
    uint32_t a;
    uint8_t i,d,started=0;
    if(v<0) { *p++='-'; a=0u-(uint32_t)v; } else a=(uint32_t)v;
    for(i=0;i<10;i++) {
        d=0;
        while(a>=powers[i]) { a-=powers[i]; d++; }
        if(d || started || i==9) { *p++=(char)('0'+d); started=1; }
    }
    *p=0; return p;
}
static HIGH void diag_ip(uint8_t row,const char *name,const uint8_t *ip)
{
    uint8_t i;
    char *p=append(status,name);
    for(i=0;i<4;i++) {
        if(i) *p++='.';
        p=number(p,ip[i]);
    }
    textline(row,status);
}
static HIGH void net_diag(void)
{
    static const char hex[]="0123456789ABCDEF";
    uint8_t i;
    char *p;
    textline(6,net_phase?net_phase:"NETWORK SETUP");
    p=append(status,"SR=");p=number(p,net_sr);
    p=append(p," IR=");p=number(p,net_ir);
    p=append(p," SLOT=");number(p,cfg.slot);textline(7,status);
    diag_ip(8,"IP: ",cfg.ip);diag_ip(9,"MASK: ",cfg.mask);
    diag_ip(10,"GW: ",cfg.gateway);diag_ip(11,"SERVER: ",cfg.dest);
    p=append(status,"PORT: ");number(p,cfg.port);textline(12,status);
    p=append(status,"MAC: ");
    for(i=0;i<6;i++) {
        if(i)*p++=':';
        *p++=hex[cfg.mac[i]>>4];*p++=hex[cfg.mac[i]&15];
    }
    *p=0;textline(13,status);
}
int stream_get(void)
{
    if(rxpos==rxlen) {
        rxlen=net_read(rx,sizeof rx);rxpos=0;
        if(!rxlen)return -1;
    }
    return rx[rxpos++];
}
static __attribute__((noinline)) int read_header(void)
{
    uint8_t i=0;
    int c;
    while((size_t)i+1<sizeof header) {
        c=stream_get();if(c<0)return 0;
        if(c=='\n') { header[i]=0;return 1; }
        if(c<32||c>126)return 0;
        header[i++]=(char)c;
    }
    header[i]=0;return 0;
}
/* A2VIEW is a bounded stream of projected 2-D line endpoints.
 * Read exactly one 7-byte record, then run the local Bresenham renderer. */
static HIGH int render_lines(uint16_t count)
{
    uint8_t i,b[7],batch=0;
    uint16_t x0,x1;
    int c;
    while(count--) {
        if(abort_requested()) { view_error="CANCELLED";return 0; }
        for(i=0;i<7;i++) {
            c=stream_get();
            if(c<0) { view_error=net_error;return 0; }
            b[i]=(uint8_t)c;
        }
        x0=(uint16_t)b[1]|((uint16_t)b[2]<<8);
        x1=(uint16_t)b[4]|((uint16_t)b[5]<<8);
        if(b[0]<1||b[0]>5||x0>=SCREEN_W||x1>=SCREEN_W||b[3]>=MAP_H||b[6]>=MAP_H) {
            view_error="INVALID LINE";return 0;
        }
        gfx_line(x0,b[3],x1,b[6],b[0]);
        /* Main DHGR is already live. Keep its auxiliary half in step
         * without the cost of an 8 KiB bank copy after every line. */
        if(++batch==64 && count) { copy_aux();batch=0; }
    }
    return 1;
}
static HIGH int parse_reply(int32_t *r)
{
    const char *p=header+9;
    uint8_t i;
    if(strncmp(header,"A2VIEWOK ",9))return 0;
    for(i=0;i<7;i++)if(!parse_number(&p,r+i))return 0;
    return !*p && r[0]>=-85051128L && r[0]<=85051128L &&
           r[1]>=-180000000L && r[1]<=180000000L &&
           r[2]>=-12000 && r[2]<=12000 && r[3]>=0 && r[3]<=2 &&
           r[4]>=0 && r[4]<=line_budget && r[5]>=r[4] && r[6]==7*r[4];
}
static HIGH int fetch(void)
{
    int32_t r[7],values[11];
    char *p;
    uint8_t i;
    values[0]=latitude;values[1]=longitude;values[2]=span;
    values[3]=heading;values[4]=pitch;values[5]=altitude;
    values[6]=forward;values[7]=right;values[8]=flags;values[9]=quality;values[10]=line_budget;
    p=append(command,"A2VIEW");
    for(i=0;i<11;i++) { *p++=' ';p=number(p,values[i]); }
    p=append(p,"\n");
    view_error="INVALID SERVER REPLY";
    text_mode();textclear();
    textline(0,"RETROVIEW A2 0.2 - UTHERNET II");
    textline(2,"CONNECTING... ESC CANCELS");
    if(!net_open()) { view_error=net_error;goto bad; }
    textline(3,"REQUESTING 3D VIEW...");
    if(!net_send((const uint8_t *)command,(uint16_t)(p-command))) { view_error=net_error;goto bad; }
    rxpos=rxlen=0;
    if(!read_header()) { view_error=net_error?net_error:"BAD HEADER";goto bad; }
    if(strncmp(header,"A2VIEWOK ",9)) { view_error=header;goto bad; }
    if(!parse_reply(r))goto bad;
    /* Clear both displayed banks before showing the new scene. */
    gfx_clear();
    copy_aux();
    graphics_mode();
    if(!render_lines((uint16_t)r[4]))goto bad;
    net_close();
    latitude=r[0];longitude=r[1];ground=r[2];dem=(uint8_t)r[3];
    drawn=r[4];total=r[5];
    forward=right=0;
    p=append(status,"AGL ");p=number(p,altitude);
    p=append(p," HDG ");p=number(p,heading);
    p=append(p," P ");p=number(p,pitch);
    p=append(p,dem?" DEM ":" FLAT ");p=number(p,drawn);append(p,"L ?");
    gfx_text(0,191,status);
    copy_aux();
    return 1;
bad:
    text_mode();net_close();return 0;
}
/* A2FIND uses the map server's suggested map span on the wire.
 * Validate it using the map limits, but keep the viewer's current span. */
static HIGH int parse_view(const char **p,int32_t *r)
{
    return parse_number(p,r) && parse_number(p,r+1) && parse_number(p,r+2)
        && r[0]>=-85051128L && r[0]<=85051128L
        && r[1]>=-180000000L && r[1]<=180000000L
        && r[2]>=10 && r[2]<=10000000L;
}
#include "a2search.h"
static HIGH void help(void)
{
    char *p;
    text_mode();textclear();
    textline(0,"RETROVIEW A2 0.2");
    textline(2,"W/S FORWARD/BACK  A/D TURN");
    textline(3,"Q/E STRAFE  U/J CLIMB/DESCEND");
    textline(4,"I/K PITCH DOWN/UP  +/- MOVE STEP");
    textline(5,"B BUILDINGS  G TERRAIN GRID");
    textline(6,"F FIND  R REFRESH  ? HELP  X QUIT");
    textline(7,"ESC CANCELS REQUEST OR QUITS");
    p=append(status,"LAT E6 ");number(p,latitude);textline(9,status);
    p=append(status,"LON E6 ");number(p,longitude);textline(10,status);
    p=append(status,"GROUND M ");number(p,ground);textline(11,status);
    p=append(status,"ALTITUDE M ");number(p,ground+altitude);textline(12,status);
    p=append(status,"MOVE STEP M ");number(p,step);textline(13,status);
    p=append(status,"SPAN M ");number(p,span);textline(14,status);
    textline(16,"(C) OPENSTREETMAP CONTRIBUTORS");
    p=append(status,"LINES ");p=number(p,drawn);p=append(p,"/");number(p,total);textline(17,status);
    textline(18,"SERVER 3D / LOCAL BRESENHAM");
    textline(19,"PRESS ANY KEY");
    (void)key();
}
static int32_t bound(int32_t n,int32_t lo,int32_t hi) {
    if(n<lo)return lo;
    if(n>hi)return hi;
    return n;
}
#ifndef UI_TEST
int main(void)
{
    uint8_t c,ok;
    text_mode();textclear();
    if((uintptr_t)screens!=0x4000u||(uintptr_t)shadow_low!=0x0800u) {
        textline(0,"DHGR / SHADOW LAYOUT ERROR");
        textline(2,"CHECK RETROVIEW.MAP");(void)key();return 1;
    }
    textline(0,"READING RETROVIEW.CFG...");
    if(!config_load()) {
        textline(2,config_error);textline(4,"PRESS ANY KEY TO RETURN");(void)key();return 1;
    }
    latitude=cfg.lat;longitude=cfg.lon;span=cfg.span;
    altitude=cfg.altitude;heading=cfg.heading;pitch=cfg.pitch;quality=cfg.quality;step=cfg.step;line_budget=cfg.line_budget;
    gfx_init();
    textline(0,cfg.dhcp?"DHCP / INITIALIZING UTHERNET II...":"INITIALIZING UTHERNET II...");
    if(!net_init()) {
        textline(2,net_error);net_diag();(void)key();return 1;
    }
    for(;;) {
        ok=(uint8_t)fetch();
        if(!ok) {
            text_mode();textclear();textline(0,"VIEW REQUEST FAILED");
            textline(2,view_error?view_error:"UNKNOWN ERROR");
            textline(4,"F FIND  R RETRY  C CANCEL  X QUIT");
            net_diag();
        }
        for(;;) {
            c=key();
            if(c=='X'||c==27) { text_mode();textclear();return 0; }
            if(c=='?') {
                help();
                if(ok)graphics_mode();
                else { textclear();textline(0,"F FIND  R RETRY  C CANCEL  X QUIT"); }
                continue;
            }
            /* Searching is available even after a scene fetch failed
             * (e.g. the starting point is outside DEM coverage). */
            if(c=='F'||c=='/') {
                if(search())break;
                if(ok)graphics_mode();
                else { textclear();textline(0,"F FIND  R RETRY  C CANCEL  X QUIT"); }
                continue;
            }
            if(c=='R'||c==' ')break;
            if(!ok) { if(c=='C') { forward=right=0;break; } continue; }
            if(c=='W'||c==11)forward=step;
            else if(c=='S'||c==10)forward=-step;
            else if(c=='A'||c==8)heading=(heading+345)%360;
            else if(c=='D'||c==21)heading=(heading+15)%360;
            else if(c=='Q')right=-step;
            else if(c=='E')right=step;
            else if(c=='U')altitude=bound(altitude+25,5,5000);
            else if(c=='J')altitude=bound(altitude-25,5,5000);
            else if(c=='I')pitch=bound(pitch+5,-10,80);
            else if(c=='K')pitch=bound(pitch-5,-10,80);
            else if(c=='+'||c=='=') { step=bound(step*2,10,1000);continue; }
            else if(c=='-') { step=bound(step/2,10,1000);continue; }
            else if(c=='B')flags^=1;
            else if(c=='G')flags^=2;
            else continue;
            break;
        }
    }
}
#endif
