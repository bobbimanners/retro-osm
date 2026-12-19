#include "w5100.h"
#include "config.h"
#define REG (*(volatile uint8_t *)(0xc080u+16u*WIZ_SLOT+4u))
#define AH (*(volatile uint8_t *)(0xc080u+16u*WIZ_SLOT+5u))
#define AL (*(volatile uint8_t *)(0xc080u+16u*WIZ_SLOT+6u))
#define DATA (*(volatile uint8_t *)(0xc080u+16u*WIZ_SLOT+7u))
#define MR 0x0400
#define CR 0x0401
#define IR 0x0402
#define SR 0x0403
#define PORT 0x0404
#define DIPR 0x040c
#define DPORT 0x0410
#define TX_FREE 0x0420
#define TX_WR 0x0424
#define RX_SIZE 0x0426
#define RX_RD 0x0428
#define TX_BASE 0x4000
#define RX_BASE 0x6000
#define MASK 0x07ff
#define POLLS 60000u
const char *net_error;
static const uint8_t ip[]={CLIENT_IP}, mask[]={SUBNET_IP}, gateway[]={GATEWAY_IP};
static const uint8_t dest[]={SERVER_IP}, mac[]={CLIENT_MAC};
static uint16_t local_port=49152;
static void seek(uint16_t a) { AH=(uint8_t)(a>>8); AL=(uint8_t)a; }
static uint8_t rd(uint16_t a) { seek(a); return DATA; }
static void wr(uint16_t a,uint8_t v) { seek(a); DATA=v; }
static uint16_t rd16(uint16_t a)
{
    uint16_t hi;
    seek(a); hi=(uint16_t)DATA<<8; return hi|DATA;
}
static uint16_t stable16(uint16_t a)
{
    uint16_t v=rd16(a),w;
    uint8_t i=8;
    do { w=rd16(a); if(v==w) return w; v=w; } while(--i);
    return 0;
}
static void wr16(uint16_t a,uint16_t v)
{
    seek(a); DATA=(uint8_t)(v>>8); DATA=(uint8_t)v;
}
static void block(uint16_t a,const uint8_t *p,uint8_t n)
{
    seek(a); while(n--) DATA=*p++;
}
static int command(uint8_t c)
{
    uint16_t n=POLLS;
    wr(CR,c);
    while(rd(CR)) if(!--n) { net_error="W5100 CMD TIMEOUT"; return 0; }
    return 1;
}
static int wait_status(uint8_t expect)
{
    uint16_t n=POLLS;
    do {
        if(rd(SR)==expect) return 1;
        if(rd(IR)&8) { net_error="TCP TIMEOUT"; return 0; }
        if(abort_requested()) { net_error="CANCELLED"; return 0; }
    } while(--n);
    net_error="TCP STATE TIMEOUT"; return 0;
}
__attribute__((section(".hightext"),noinline)) int net_init(void)
{
    uint16_t n=POLLS;
    if(!(ip[0]|ip[1]|ip[2]|ip[3]) || !(dest[0]|dest[1]|dest[2]|dest[3])) {
        net_error="EDIT CONFIG.H IP ADDRESSES"; return 0;
    }
    REG=0x80;
    while(REG&0x80) if(!--n) { net_error="NO W5100 IN SLOT"; return 0; }
    REG=3;
    if((REG&3)!=3) { net_error="NO W5100 IN SLOT"; return 0; }
    block(0x0001,gateway,4); block(0x0005,mask,4);
    block(0x0009,mac,6); block(0x000f,ip,4);
    wr(0x001a,0x55); wr(0x001b,0x55);
    wr16(0x0017,2000); wr(0x0019,5);
    return 1;
}
__attribute__((section(".hightext"),noinline)) void net_close(void)
{
    if(rd(SR)==0x17 || rd(SR)==0x1c) (void)command(8);
    (void)command(0x10); wr(IR,0xff);
}
__attribute__((section(".hightext"),noinline)) int net_open(void)
{
    net_close();
    wr(MR,0x01); wr16(PORT,++local_port);
    if(!command(1) || !wait_status(0x13)) return 0;
    block(DIPR,dest,4); wr16(DPORT,SERVER_PORT);
    return command(4) && wait_status(0x17);
}
__attribute__((section(".hightext"),noinline)) int net_send(const uint8_t *p,uint16_t n)
{
    uint16_t count=POLLS,offset,ptr,i,part,left=n;
    if(!n || n>2048) return 0;
    while(stable16(TX_FREE)<n) {
        if(!--count || abort_requested() || rd(SR)!=0x17) {
            net_error="SEND BUFFER TIMEOUT"; return 0;
        }
    }
    ptr=rd16(TX_WR); offset=ptr&MASK;
    while(left) {
        part=2048-offset; if(part>left) part=left;
        seek(TX_BASE+offset);
        for(i=0;i<part;i++) DATA=*p++;
        left-=part; offset=0;
    }
    wr16(TX_WR,ptr+n); wr(IR,0x18);
    if(!command(0x20)) return 0;
    count=POLLS;
    do {
        uint8_t flags=rd(IR);
        if(flags&0x10) { wr(IR,0x10); return 1; }
        if((flags&8) || abort_requested()) break;
    } while(--count);
    net_error="SEND TIMEOUT"; return 0;
}
__attribute__((section(".hightext"),noinline)) uint16_t net_read(uint8_t *p,uint16_t capacity)
{
    uint16_t count=POLLS,n,ptr,offset,part,left,i;
    do {
        n=stable16(RX_SIZE);
        if(n) break;
        if(rd(SR)!=0x17 || rd(IR)&8 || abort_requested()) {
            net_error="TCP CLOSED OR CANCELLED"; return 0;
        }
    } while(--count);
    if(!n) { net_error="RECEIVE TIMEOUT"; return 0; }
    if(n>capacity) n=capacity;
    ptr=rd16(RX_RD); offset=ptr&MASK; left=n;
    while(left) {
        part=2048-offset; if(part>left) part=left;
        seek(RX_BASE+offset);
        for(i=0;i<part;i++) *p++=DATA;
        left-=part; offset=0;
    }
    wr16(RX_RD,ptr+n);
    if(!command(0x40)) return 0;
    wr(IR,4);
    return n;
}
