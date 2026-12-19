#ifndef RETROMAP_W5100_H
#define RETROMAP_W5100_H
#include <stdint.h>
/* Single socket; all calls return 0 on failure except net_read, which
 * returns a positive byte count or zero on EOF, timeout or cancellation. */
int net_init(void);
int net_open(void);
int net_send(const uint8_t *p,uint16_t n);
uint16_t net_read(uint8_t *p,uint16_t capacity);
void net_close(void);
extern const char *net_error;
int abort_requested(void);
#endif
