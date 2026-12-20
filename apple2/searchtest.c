/* Native test of the actual search UI and parser, no hardware required. */
#include <assert.h>
#include <stdio.h>
#define UI_TEST
#define main apple2_program
#include "retromap.c"
#undef main
uint8_t config_stage;
uint8_t config_read(void) { return 1; }
const char *net_error,*net_phase;
uint8_t net_sr,net_ir;
static const char *keys,*reply;
static char sent[128];
static unsigned closes,opens;
uint8_t test_key(void) { assert(*keys);return (uint8_t)*keys++; }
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
    origin_set=1;origin_lat=43500000L;origin_lon=-79000000L;
    keys="X";reply="ROUTED 17 2300 120 43510000 -79001000 3000\n";
    assert(route_plan(0));
    assert(!strcmp(sent,"ROUTE fastest 43500000 -79000000 43500000 -79000000\n"));
    assert(route_id==17 && latitude==43510000L && longitude==-79001000L && span==3000);
    keys="X";reply="ERR no connected car route\n";assert(!route_plan(1));assert(route_id==17);
    keys="X";reply="ROUTED 18 2300 120 90000000 -79001000 3000\n";
    assert(!route_plan(0));assert(route_id==17 && latitude==43510000L);
    keys="\r";reply="TURN 0 5 43511000 -79002000 200 12\nStart on Long Road\n";
    assert(turn_step(0));
    assert(!strcmp(sent,"TURN 17 0\n"));
    assert(turn_count==5 && turn_index==0 && latitude==43511000L && longitude==-79002000L && span==1500);
    keys="\x1b";reply="TURN 1 5 43512000 -79003000 350 55\nTurn right onto Another Road\n";
    assert(!turn_step(1)); assert(turn_index==0 && latitude==43511000L);
    keys="\r";reply="TURN 1 5 43512000 -79003000 350 55\nTurn right onto Another Road\n";
    assert(turn_step(1)); assert(turn_index==1 && latitude==43512000L);
    keys="X";reply="TURN 2 5 90000000 1 100 1\nBad location\n";
    assert(!turn_step(2));assert(turn_index==1);
    keys="X";reply="TURN 2 5 43512000 -79003000 0 0\n";
    assert(!turn_step(2));assert(turn_index==1);
    keys="X";reply="ERR route expired; calculate again\n";
    assert(!turn_step(2));assert(turn_index==1);
    puts("Apple II paged directions, recenter, cancel and errors passed");
    puts("Apple II route command, reply and error passed");
    puts("Apple II search entry, fragmented response, selection, cancel and errors passed");
    return 0;
}
