#include "mapcore.h"
#include <string.h>
/* Must be placed at $4000 by the ProDOS linker (checked before use).
 * First 8 KiB = actual main DHGR page 2, then upper 2.5 KiB of aux shadow.
 * Lower 5.5 KiB of auxiliary shadow lives at $0800-$1DFF.
 * No read-bank switching while executing C code. */
uint8_t screens[PAGE_BYTES+SHADOW_HIGH_BYTES] __attribute__((section(".dhgr"),aligned(8192),used));
uint8_t shadow_low[SHADOW_LOW_BYTES] __attribute__((section(".shadowlow"),used));
/* The scanline address pattern repeats every 64 rows, with a +40
 * byte offset per repetition. Shrink this table to 128 bytes so the
 * entire 256-byte I/O union can live in low scratch. */
static uint16_t rows[64] LOWSCRATCH;
/* DHGR x mapping repeats every 56 pixels (8 seven-bit groups).
 * Pack the local byte number and bit number together in one 56-byte
 * table. Reduce x by multiples of 56 using four bounded comparisons,
 * saving 504 bytes over the old 560-entry table. */
#define X7(n) (n)*8,(n)*8+1,(n)*8+2,(n)*8+3,(n)*8+4,(n)*8+5,(n)*8+6
static const uint8_t xpacked[56]={X7(0),X7(1),X7(2),X7(3),X7(4),X7(5),X7(6),X7(7)};
#undef X7
static const uint8_t xmask[7]={1,2,4,8,16,32,64};
uint16_t map_lines,map_vertices,map_labels;
static uint16_t remaining;
void gfx_init(void)
{
    uint8_t y;
    for(y=0;y<64;y++)
        rows[y]=((uint16_t)(y&7)<<10)+((uint16_t)(y>>3)<<7);
}
void gfx_clear(void) { memset(screens,0,sizeof screens); memset(shadow_low,0,sizeof shadow_low); }
void gfx_pixel(uint16_t x,uint8_t y,uint8_t on)
{
    uint16_t offset;
    uint8_t b=0,m,t,*p;
    if(x>=SCREEN_W || y>=SCREEN_H) return;
    if(x>=448) { x-=448; b=64; }
    if(x>=224) { x-=224; b+=32; }
    if(x>=112) { x-=112; b+=16; }
    if(x>=56) { x-=56; b+=8; }
    t=xpacked[(uint8_t)x];
    b+=(uint8_t)(t>>3); m=xmask[t&7];
    offset=rows[y&63]+(b>>1);
    if(y>=128) offset+=80;
    else if(y>=64) offset+=40;
    if(b&1) p=screens+offset;
    else if(offset<SHADOW_LOW_BYTES) p=shadow_low+offset;
    else p=screens+SHADOW_HIGH_BYTES+offset;
    if(on) *p|=m; else *p&=(uint8_t)~m;
}
void gfx_line(uint16_t x0,uint8_t y0,uint16_t x1,uint8_t y1,uint8_t style)
{
    int16_t x=x0,y=y0,dx=(int16_t)x1-x,dy=(int16_t)y1-y,sx=1,sy=1,err,e2;
    uint8_t phase=0,on;
    if(dx<0) { dx=-dx; sx=-1; }
    if(dy<0) { dy=-dy; sy=-1; }
    err=dx-dy;
    for(;;) {
        on=1;
        if(style==1 || style==3) on=(phase&3)==0;
        else if(style==2) on=(phase&3)<2;
        else if(style==4) on=(phase&7)<5;
        if(on) {
            gfx_pixel((uint16_t)x,(uint8_t)y,1);
#ifdef A2_ROUTING
            if(style==11) {
                uint8_t i;
                for(i=0;i<7;i++) gfx_pixel((uint16_t)(x+i-3),(uint8_t)y,1);
                if(y>0) gfx_pixel((uint16_t)x,(uint8_t)(y-1),1);
                if(y+1<MAP_H) gfx_pixel((uint16_t)x,(uint8_t)(y+1),1);
            }
#endif
            if(style==7 || style==8) gfx_pixel((uint16_t)(x+1),(uint8_t)y,1);
            if(style==8 && y+1<MAP_H) gfx_pixel((uint16_t)x,(uint8_t)(y+1),1);
        }
        if(x==(int16_t)x1 && y==(int16_t)y1) break;
        e2=err*2;
        if(e2>-dy) { err-=dy; x+=sx; }
        if(e2<dx) { err+=dx; y+=sy; }
        phase++;
    }
}
/* Original compact 5x7 uppercase bitmap font. Horizontally double pixels
 * to account for the narrow DHGR dots. */
static const uint8_t letters[36][7]={
 {14,17,17,31,17,17,17},{30,17,17,30,17,17,30},{14,17,16,16,16,17,14},
 {30,17,17,17,17,17,30},{31,16,16,30,16,16,31},{31,16,16,30,16,16,16},
 {14,17,16,23,17,17,14},{17,17,17,31,17,17,17},{14,4,4,4,4,4,14},
 {7,2,2,2,2,18,12},{17,18,20,24,20,18,17},{16,16,16,16,16,16,31},
 {17,27,21,21,17,17,17},{17,25,21,19,17,17,17},{14,17,17,17,17,17,14},
 {30,17,17,30,16,16,16},{14,17,17,17,21,18,13},{30,17,17,30,20,18,17},
 {15,16,16,14,1,1,30},{31,4,4,4,4,4,4},{17,17,17,17,17,17,14},
 {17,17,17,17,17,10,4},{17,17,17,21,21,27,17},{17,17,10,4,10,17,17},
 {17,17,10,4,4,4,4},{31,1,2,4,8,16,31},
 {14,17,19,21,25,17,14},{4,12,4,4,4,4,14},{14,17,1,2,4,8,31},
 {30,1,1,14,1,1,30},{2,6,10,18,31,2,2},{31,16,16,30,1,1,30},
 {14,16,16,30,17,17,14},{31,1,2,4,8,8,8},{14,17,17,14,17,17,14},
 {14,17,17,15,1,1,14}
};
static uint8_t glyph_row(uint8_t c,uint8_t y)
{
    if(c>='a' && c<='z') c-=32;
    if(c>='A' && c<='Z') return letters[c-'A'][y];
    if(c>='0' && c<='9') return letters[26+c-'0'][y];
    if(c=='-') return y==3?14:0;
    if(c=='.') return y==6?4:0;
    if(c==':') return y==2 || y==5?4:0;
    if(c=='/') return (uint8_t)(1u<<(y*5/7));
    if(c=='+') return y==3?14:(y==2 || y==4?4:0);
    if(c=='?') return y==0?14:y==1?17:y==2?2:y==3||y==6?4:0;
    if(c==',') return y==5?4:y==6?8:0;
    if(c=='(') return y==0||y==6?2:4;
    if(c==')') return y==0||y==6?8:4;
    return 0;
}
static void glyph(uint16_t x,uint8_t baseline,uint8_t c)
{
    uint8_t row,col,bits,on,y;
    if(baseline<6) return;
    for(row=0;row<7;row++) {
        y=baseline-6+row; bits=glyph_row(c,row);
        for(col=0;col<6;col++) {
            on=col<5 && (bits&(16u>>col));
            gfx_pixel(x+2*col,y,on); gfx_pixel(x+2*col+1,y,on);
        }
    }
}
void gfx_text(uint16_t x,uint8_t baseline,const char *s)
{
    while(*s && x+11<SCREEN_W) { glyph(x,baseline,(uint8_t)*s++); x+=12; }
}
static int get(void)
{
    int v;
    if(!remaining) return -1;
    v=stream_get(); if(v>=0) remaining--;
    return v;
}
static int point(uint16_t *x,uint8_t *y)
{
    int a=get(),b,c,d;
    if(a<0) return 0;
    b=get(); c=get(); d=get();
    if(b<0 || c<0 || d!=0) return 0;
    *x=(uint16_t)a|((uint16_t)b<<8); *y=(uint8_t)c;
    return *x<SCREEN_W && *y<MAP_H;
}
__attribute__((section(".hightext"),noinline)) int map_render(uint16_t length,uint16_t visible,uint8_t labels)
{
    int op,style,n,c;
    uint16_t x,x1;
    uint8_t y,y1,draw;
    remaining=length; map_lines=map_vertices=map_labels=0;
    while(remaining) {
        if(abort_requested()) return 0;
        op=get();
        if(op==0) return remaining==0;
        if(op==1) {
            style=get(); n=get();
#ifdef A2_ROUTING
            if(style<1 || (style>8 && style!=11) || n<2 || !point(&x,&y)) return 0;
            draw=style==11 || !!(visible&(1u<<style));
#else
            if(style<1 || style>8 || n<2 || !point(&x,&y)) return 0;
            draw=!!(visible&(1u<<style));
#endif
            map_lines++; map_vertices+=(uint16_t)n;
            while(--n) {
                if(!point(&x1,&y1)) return 0;
                if(draw) gfx_line(x,y,x1,y1,(uint8_t)style);
                x=x1; y=y1;
            }
        } else if(op==2) {
            if(!point(&x,&y)) return 0;
            n=get(); if(n<1) return 0;
            map_labels++;
            while(n--) {
                c=get(); if(c<0) return 0;
                if(labels && x+11<SCREEN_W) glyph(x,y,(uint8_t)c);
                x+=12;
            }
        } else if(op==5) {
            uint16_t width,xx;
            uint8_t height,yy,bit;
            int lo,hi;
            style=get();
            if(style<1 || style>8 || !point(&x,&y)) return 0;
            lo=get(); hi=get(); c=get();
            if(lo<0 || hi<0 || c<1) return 0;
            width=(uint16_t)lo|((uint16_t)hi<<8); height=(uint8_t)c;
            if(!width || width>SCREEN_W-x || height>MAP_H-y) return 0;
            draw=labels && (visible&(1u<<style)); map_labels++;
            for(yy=0;yy<height;yy++) {
                c=0;
                for(xx=0;xx<width;xx++) {
                    bit=(uint8_t)(xx&7);
                    if(!bit) { c=get(); if(c<0) return 0; }
                    if(draw && (c&(128u>>bit))) gfx_pixel(x+xx,y+yy,1);
                }
            }
        } else return 0;
    }
    return 0;
}
