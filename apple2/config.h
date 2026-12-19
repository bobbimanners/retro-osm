#ifndef RETROMAP_CONFIG_H
#define RETROMAP_CONFIG_H
/* Edit these values before building. Use a reserved, unused LAN address.
 * The W5100 is initialized in hardware TCP mode, not IP65 MACRAW mode. */
#define WIZ_SLOT 5
#define CLIENT_IP 192,168,10,120
#define SUBNET_IP 255,255,255,0
#define GATEWAY_IP 0,0,0,0
#define SERVER_IP 192,168,10,3
#define SERVER_PORT 8765
/* Unique locally administered unicast MAC; edit if another machine uses it. */
#define CLIENT_MAC 0x02,0x52,0x4d,0x00,0x00,0x01
#define START_LAT 43750000L
#define START_LON (-79580000L)
#define START_SPAN 6000L
#endif
