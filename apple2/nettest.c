#include <assert.h>
#include <stdio.h>
#define NET_TEST
#include "w5100.c"
uint8_t config_stage;
uint8_t config_read(void) { return 1; }
int abort_requested(void) { return 0; }
void net_progress(const char *s) { (void)s; }
int main(void)
{
    char text[]="slot=5\rmode=static\nserver=maps.lan\r\nip=192.168.2.5\nport=65535\nlon_e6=-79580000\n";
    char bad[]="slot=8\nserver=1.2.3.4";
    char dhcp[]="mode=dhcp\nserver=1.2.3.4";
    char bom[]="\xef\xbb\xbf" "server=1.2.3.4\r\nmode=dhcp\r\x1a" "ignored";
    char hibit[]="server=1.2.3.4\x8d" "mode=dhcp";
    extern const uint8_t config_filename[];
    assert(config_filename[0]==12 && !memcmp(config_filename+1,"RETROMAP.CFG",12));
    assert(config_parse(bom)); assert(cfg.dhcp);
    assert(config_parse(hibit)); assert(cfg.dhcp);
    assert(config_parse(text));
    assert(cfg.slot==5 && cfg.port==65535 && cfg.ip[3]==5 && !cfg.dhcp);
    assert(cfg.lon==-79580000L && !strcmp(cfg.host,"maps.lan"));
    assert(!config_parse(bad)); assert(config_parse(dhcp));
    assert(cfg.dhcp && cfg.slot==3);
    assert(ip_parse("192.168.2.1",cfg.dns));
    assert(!ip_parse("256.1.1.1",cfg.dns));
    assert(dhcp_packet(1)==300 && packet[0]==1 && packet[240]==53);
    packet[0]=2;packet[16]=192;packet[17]=168;packet[18]=2;packet[19]=100;
    packet[242]=2;packet[243]=54;packet[244]=4;
    packet[245]=192;packet[246]=168;packet[247]=2;packet[248]=1;packet[249]=255;
    assert(dhcp_reply(250,2)); assert(offered[3]==100 && server[3]==1);
    assert(!dhcp_reply(245,2));
    assert(dhcp_packet(3)==300 && packet[242]==3 && packet[243]==50);
    packet[0]=2;memcpy(packet+16,offered,4);packet[242]=5;
    packet[243]=255;assert(dhcp_reply(244,5));assert(cfg.ip[3]==100);
    packet[0]=3;packet[1]='w';packet[2]='w';packet[3]='w';packet[4]=0;
    assert(skip_name(0,5)==5);
    packet[0]=192;packet[1]=12;assert(skip_name(0,2)==2);
    assert(!skip_name(0,1));
    puts("Config, DHCP message encoding/decoding and DNS name parsing passed");
    return 0;
}
