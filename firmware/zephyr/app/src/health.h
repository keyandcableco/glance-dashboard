#pragma once
#include <stdbool.h>

bool health_ok(void);           /* the heartbeat is fresh */
void health_confirmed(void);    /* the running image is confirmed: no reset at the deadline */
