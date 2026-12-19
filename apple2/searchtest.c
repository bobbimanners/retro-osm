/* Native test of the actual search UI and parser, no hardware required. */
#include <assert.h>
#include <stdio.h>
#define UI_TEST
#define main apple2_program
#include "retromap.c"
#undef main
Config cfg;
const char *config_error,*net_error,*net_phase;
uint8_t net_sr,net_ir;
static const char *keys,*reply;
static char sent[128];
static unsigned closes,opens;
uint8_t test_key(void) { assert(*keys);return (uint8_t)*keys++; }
int config_load(void) { return 0; }
int net_init(void) { return 1; }
int net_open(void) { opens++;return 1; }
void net_close(void) { closes++; }
int net_send(const uint8_t *p,uint16_t n)
{
    assert(n<sizeof sent);memcpy(sent,p,n);sent[n]=0;return 1;
}
uint16_t net_read(uint8_t *p,uint16_t capacity)
{
    uint16_t n=(uint16_t)strlen(reply);
    /* Deliberately fragment the ASCII response across receive calls. */
    if(n>13)n=13;
    if(n>capacity)n=capacity;
    memcpy(p,reply,n);reply+=n;return n;
}
void copy_aux(void) {}
int main(void)
{
    latitude=1;longitude=2;span=6000;
    keys="TORONTX\bO\r2";
    reply="FOUND 2\n43750000 -79580000 500 Toronto City Hall, Toronto, Ontario, Canada\n"
          "43500000 -79000000 1500 Another result\n";
    assert(search());
    assert(!strcmp(sent,"A2FIND TORONTO\n"));
    assert(latitude==43500000L && longitude==-79000000L && span==1500);
    assert(opens==1 && closes==1);
    keys="\x1b";assert(!search());assert(opens==1);
    keys="NONE\rX";reply="FOUND 0\n";assert(!search());
    keys="BAD\rX";reply="FOUND 1\n90000000 -12 500 Invalid latitude\n";assert(!search());
    keys="BAD\rX";reply="ERR Search disabled on server\n";assert(!search());
    assert(latitude==43500000L && longitude==-79000000L && span==1500);
    puts("Apple II search entry, fragmented response, selection, cancel and errors passed");
    return 0;
}
