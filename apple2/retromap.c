/* RetroMap A2 v0.3. ProDOS 8, Enhanced //e, extended 80-col RAM.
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
#else
#define IO(a) (*(volatile uint8_t *)(uintptr_t)(a))
#endif
#define SW(a) (IO(a)=0)
extern void copy_aux(void);
static int32_t latitude,longitude,span;
#ifdef A2_ROUTING
static int32_t origin_lat,origin_lon,route_id;
#ifdef A2_DIRECTIONS
static int32_t turn_index,turn_count;
#endif
static uint8_t origin_set;
#endif
static uint16_t visible=0x01fe;
static uint8_t labels=1;
/* Requests are sent in full before receiving any reply. No command or
 * status text is needed while reading from the network; after net_close
 * we can reuse the receive storage for status or the next command. */
static union {
    uint8_t rx[256];
    char command[100];
} io_buffer LOWSCRATCH;
#define rx io_buffer.rx
#define command io_buffer.command
#define status command
static char header[128] LOWSCRATCH;
static uint16_t rxpos,rxlen;
static const char *map_error;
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
static HIGH int parse_location(const char **p,int32_t *r)
{
    return parse_number(p,r) && parse_number(p,r+1)
        && r[0]>=-85051128L && r[0]<=85051128L
        && r[1]>=-180000000L && r[1]<=180000000L;
}
/* Relocate from upper code into the room freed in low BSS. */
static __attribute__((noinline)) int parse_view(const char **p,int32_t *r)
{
    return parse_location(p,r) && parse_number(p,r+2)
        && r[2]>=10 && r[2]<=10000000L;
}
int stream_get(void)
{
    if(rxpos==rxlen) {
        rxlen=net_read(rx,sizeof rx); rxpos=0;
        if(!rxlen) return -1;
    }
    return rx[rxpos++];
}
static __attribute__((noinline)) int read_header(void)
{
    uint8_t i=0;
    int c;
    while((size_t)i+1<sizeof header) {
        c=stream_get(); if(c<0) return 0;
        if(c=='\n') { header[i]=0; return 1; }
        if(c<32 || c>126) return 0;
        header[i++]=(char)c;
    }
    header[i]=0; return 0;
}
static __attribute__((section(".hightext"),noinline)) int fetch(int8_t dx,int8_t dy,int8_t zoom)
{
    int32_t r[3],n;
    const char *p;
    char *q=command;
    map_error="INVALID SERVER REPLY";
    q=append(q,"A2MAP2 "); q=number(q,latitude); *q++=' ';
    q=number(q,longitude); *q++=' '; q=number(q,span); *q++=' ';
    q=number(q,dx); *q++=' '; q=number(q,dy); *q++=' ';
    q=number(q,zoom);
#ifdef A2_ROUTING
    if(route_id) { *q++=' '; q=number(q,route_id); }
#endif
    q=append(q,"\n");
    text_mode(); textclear();
    textline(0,"RETROMAP A2 0.3 - UTHERNET II");
    textline(2,"CONNECTING... ESC CANCELS");
    if(!net_open()) { map_error=net_error; goto bad; }
    textline(3,"REQUESTING MAP...");
    if(!net_send((const uint8_t *)command,(uint16_t)(q-command))) { map_error=net_error; goto bad; }
    rxpos=rxlen=0;
    if(!read_header()) { map_error=net_error?net_error:"BAD HEADER"; goto bad; }
    if(strncmp(header,"A2OK ",5)) { map_error=header; goto bad; }
    p=header+5;
    if(!parse_view(&p,r)||!parse_number(&p,&n)|| *p || n<1 || n>32768) goto bad;
    textline(4,"DRAWING... ESC CANCELS");
    gfx_clear();
    if(!map_render((uint16_t)n,visible,labels)) { map_error="MAP CANCELLED OR TRUNCATED"; goto bad; }
    net_close();
    latitude=r[0]; longitude=r[1]; span=r[2];
    q=append(status,"(C) OPENSTREETMAP CONTRIBUTORS "); q=number(q,span);
    q=append(q,"M F?");
    gfx_text(0,191,status);
    textline(5,"COPYING AUX...");
    copy_aux();
    graphics_mode();
    return 1;
bad:
    net_close(); return 0;
}
/* Search in text mode. Use existing buffers for requests/lines, keep just
 * five integer coordinate triples on the software stack. The map pixels
 * are untouched until a result is selected. */
static HIGH int search(void)
{
    int32_t result[5][3];
    uint8_t c,n=0,count,i,row;
    char *q=command+7,*label;
    const char *p,*err="INVALID SEARCH REPLY";
    text_mode(); textclear();
    textline(0,"FIND PLACE OR ADDRESS");
    textline(4,"RETURN SEARCH  ESC CANCEL");
    append(command,"A2FIND ");
    for(;;) {
        q[n]='_'; q[n+1]=0;
        textline(1,q); textline(2,n>=40?q+40:"");
        c=key();
        q[n]=0;
        if(c==27)return 0;
        if(c==13) { if(n)break; }
        else if(c==8 || c==127) { if(n)q[--n]=0; }
        else if(c>=32 && c<=126 && n<76) { q[n++]=(char)c;q[n]=0; }
    }
    q[n++]='\n'; q[n]=0;
    textline(4,"CONNECTING... ESC CANCELS");
    if(!net_open()) { err=net_error;goto bad; }
    textline(4,"SEARCHING... ESC CANCELS");
    if(!net_send((const uint8_t *)command,(uint16_t)(q-command+n))) { err=net_error;goto bad; }
    rxpos=rxlen=0;
    if(!read_header()) { err=net_error?net_error:"NO SEARCH REPLY";goto bad; }
    if(!strncmp(header,"ERR ",4)) { err=header;goto bad; }
    if(strncmp(header,"FOUND ",6)||header[6]<'0'||header[6]>'5'||header[7])goto bad;
    count=(uint8_t)(header[6]-'0');
    textline(4,count?"SELECT A RESULT":"NO MATCHES");
    for(i=0;i<count;i++) {
        if(!read_header())goto bad;
        p=header;
        if(!parse_view(&p,result[i]) || *p!=' ' || !p[1])goto bad;
        /* Reuse the separator and last span digit as the result prefix. */
        label=(char *)p-1;
        label[0]=(char)('1'+i);label[1]=' ';
        row=(uint8_t)(6+i*2);
        textline(row,label);
        if(strlen(label)>40)textline(row+1,label+40);
    }
    net_close();
    textline(18,count?"1-5 SELECT   ESC CANCEL":"ANY KEY: RETURN");
    if(!count) { (void)key();return 0; }
    for(;;) {
        c=key();
        if(c==27 || c=='Q')return 0;
        if(c>='1' && c<'1'+count) {
            i=(uint8_t)(c-'1');
            latitude=result[i][0];longitude=result[i][1];span=result[i][2];
            return 1;
        }
    }
bad:
    net_close();
    textline(18,err?err:"SEARCH FAILED");
    if(err && strlen(err)>40)textline(19,err+40);
    textline(21,"ANY KEY: RETURN");
    (void)key();
    return 0;
}
#ifdef A2_ROUTING
/* Route and turn requests both start with a single ASCII reply line. */
static HIGH int route_header(char *end)
{
    if(!net_open() || !net_send((const uint8_t *)command,(uint16_t)(end-command))) return 0;
    rxpos=rxlen=0;
    return read_header();
}
static HIGH int route_plan(uint8_t shortest)
{
    int32_t r[6];
    uint8_t i;
    const char *p,*err="INVALID ROUTE REPLY";
    char *q;
    text_mode(); textclear();
    if(!origin_set) {
        textline(0,"SET ORIGIN WITH O FIRST");
        goto wait;
    }
    textline(0,"CALCULATING ROUTE... ESC CANCELS");
    q=append(command,shortest?"ROUTE shortest ":"ROUTE fastest ");
    q=number(q,origin_lat); *q++=' '; q=number(q,origin_lon); *q++=' ';
    q=number(q,latitude); *q++=' '; q=number(q,longitude); q=append(q,"\n");
    if(!route_header(q)) { err=net_error; goto bad; }
    if(strncmp(header,"ROUTED ",7)) { err=header; goto bad; }
    p=header+7;
    for(i=0;i<3;i++) if(!parse_number(&p,&r[i])) goto bad;
    if(r[0]<=0 || r[1]<0 || r[2]<0 || !parse_view(&p,r+3) || *p) goto bad;
    net_close();
    route_id=r[0]; latitude=r[3]; longitude=r[4]; span=r[5];
#ifdef A2_DIRECTIONS
    turn_count=0;
#endif
    q=append(status,"DISTANCE M: "); number(q,r[1]); textline(2,status);
    q=append(status,"TIME SEC: "); number(q,r[2]); textline(3,status);
    textline(5,"ANY KEY: MAP"); (void)key();
    return 1;
bad:
    net_close(); textline(2,err?err:"ROUTE FAILED");
wait:
    textline(5,"ANY KEY: RETURN"); (void)key(); return 0;
}
#ifdef A2_DIRECTIONS
/* Fetch one instruction at a time; reuse the command and header buffers.
 * Return commits the selected manoeuvre and redraws the map. ESC keeps
 * the previous viewport and selected instruction. */
static HIGH int turn_step(int32_t wanted)
{
    int32_t r[6];
    uint8_t i;
    const char *p,*err="INVALID TURN REPLY";
    char *q;
    text_mode(); textclear(); textline(0,"LOADING TURN... ESC CANCELS");
    q=append(command,"TURN "); q=number(q,route_id); *q++=' ';
    q=number(q,wanted); q=append(q,"\n");
    if(!route_header(q)) { err=net_error; goto bad; }
    if(strncmp(header,"TURN ",5)) { err=header; goto bad; }
    p=header+5;
    if(!parse_number(&p,r) || !parse_number(&p,r+1) ||
       !parse_location(&p,r+2) || !parse_number(&p,r+4) || !parse_number(&p,r+5) ||
       *p || r[0]!=wanted || r[0]<0 || r[0]>=r[1] ||
       r[4]<0 || r[5]<0 || !read_header() || !header[0] || strlen(header)>80) goto bad;
    net_close();
    q=append(status,"TURN "); q=number(q,r[0]+1); *q++='/'; number(q,r[1]); textline(0,status);
    textline(2,header); if(strlen(header)>40) textline(3,header+40);
    q=append(status,"DISTANCE TO NEXT M: "); number(q,r[4]); textline(5,status);
    textline(7,"RETURN MAP  ESC CANCEL");
    do { i=key(); } while(i!=13 && i!=27);
    if(i==27) return 0;
    turn_index=r[0]; turn_count=r[1];
    latitude=r[2]; longitude=r[3]; span=1500;
    return 1;
bad:
    net_close(); textline(2,err?err:"TURN FAILED");
    textline(5,"ANY KEY: RETURN"); (void)key(); return 0;
}
#endif

#endif
static __attribute__((noinline)) void help(void)
{
    char *p=status;
    text_mode(); textclear();
    textline(0,"RETROMAP A2 0.3");
    textline(2,"HJKL/ARROWS: PAN");
    textline(3,"+/- ZOOM  F FIND  R REFRESH  Q QUIT");
    textline(4,"1 PARK  2 WATER  3 PATH  4 RAIL");
    textline(5,"5 LOCAL 6 TERTIARY 7 MAIN 8 MOTORWAY");
    textline(6,"B: LABELS    A: ALL");
    textline(7,"ESC DURING FETCH: CANCEL");
    textline(8,"ANY KEY: RETURN");
    p=append(p,"LAT E6 "); p=number(p,latitude); textline(10,status);
    p=append(status,"LON E6 "); p=number(p,longitude); textline(11,status);
    p=append(status,"WIDTH M "); p=number(p,span); textline(12,status);
    textline(15,"(C) OPENSTREETMAP CONTRIBUTORS");
#ifdef A2_ROUTING
    textline(17,"O ORIGIN  D FASTEST  S SHORTEST");
    textline(18,"C CLEAR ROUTE");
#ifdef A2_DIRECTIONS
    textline(19,"G DIRECTIONS  [ ] PREV/NEXT TURN");
#endif
#endif
    (void)key();
}
int main(void)
{
    uint8_t c,ok=0;
    int8_t dx=0,dy=0,zoom=0;
    text_mode(); textclear();
    /* The linker must reserve exactly the main DHGR page, never overwrite
     * program code, data or stack. Fail safely if the SDK layout differs. */
    if((uintptr_t)screens!=0x4000u || (uintptr_t)shadow_low!=0x0800u) {
        textline(0,"DHGR / SHADOW LAYOUT ERROR");
        textline(2,"CHECK RETROMAP.MAP");
        textline(4,"ANY KEY: RETURN");
        (void)key(); return 1;
    }
    textline(0,"READING RETROMAP.CFG...");
    if(!config_load()) {
        textline(2,config_error); textline(4,"ANY KEY: RETURN");
        (void)key(); return 1;
    }
    latitude=cfg.lat; longitude=cfg.lon; span=cfg.span;
    gfx_init();
    textline(0,cfg.dhcp?"DHCP / INITIALIZING UTHERNET II...":"INITIALIZING UTHERNET II...");
    if(!net_init()) {
        textline(2,net_error); textline(4,"ANY KEY: RETURN");
        net_diag();
        (void)key(); return 1;
    }
    for(;;) {
        ok=(uint8_t)fetch(dx,dy,zoom);
        dx=dy=zoom=0;
        if(!ok) {
            text_mode(); textclear(); textline(0,"MAP REQUEST FAILED");
            textline(2,map_error?map_error:"UNKNOWN ERROR");
            textline(4,"R RETRY  F FIND  Q QUIT  ? HELP");
            net_diag();
        }
        for(;;) {
            c=key();
            if(c=='Q' || c==27) { text_mode(); textclear(); return 0; }
            if(c=='?' || c=='T') { help(); if(ok) graphics_mode(); else { textclear(); textline(0,"R RETRY   Q QUIT"); } continue; }
            if(c=='F'||c=='/') {
                if(search())break;
                if(ok)graphics_mode();
                else { textclear();textline(0,"R RETRY  F FIND  Q QUIT"); }
                continue;
            }
#ifdef A2_ROUTING
            if(c=='O') {
                origin_lat=latitude; origin_lon=longitude; origin_set=1;
                text_mode(); textclear(); textline(0,"ORIGIN SET. ANY KEY");
                (void)key();
                if(ok)graphics_mode();
                continue;
            }
            if(c=='D'||c=='S') {
                if(route_plan(c=='S'))break;
                if(ok)graphics_mode();
                continue;
            }
#ifdef A2_DIRECTIONS
            if(route_id && (c=='G' || (turn_count && (c=='[' || c==']')))) {
                int32_t wanted=c=='G'?0:turn_index+(c==']'?1:-1);
                if(wanted>=0 && (c=='G' || wanted<turn_count) && turn_step(wanted)) break;
                if(ok) graphics_mode();
                continue;
            }
#endif
            if(c=='C') {
                route_id=0;
#ifdef A2_DIRECTIONS
                turn_count=0;
#endif
                break;
            }
#endif
            if(c=='H'||c==8) dx=-1;
            else if(c=='L'||c==21) dx=1;
            else if(c=='K'||c==11) dy=1;
            else if(c=='J'||c==10) dy=-1;
            else if(c=='+'||c=='=') zoom=1;
            else if(c=='-') zoom=-1;
            else if(c>='1'&&c<='8') visible^=(uint16_t)(1u<<(c-'0'));
            else if(c=='B') labels^=1;
            else if(c=='A') { visible=0x01fe; labels=1; }
            else if(c!='R'&&c!=' ') continue;
            break;
        }
    }
}
