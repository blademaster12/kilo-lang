#define _GNU_SOURCE
#include <stdio.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
/* lnk2 DIR NAME OUTSIDE_FILE SECS: enlaza/desenlaza y cuenta cuántas veces el archivo de fuera fue reescrito */
int main(int c, char **v) {
    int d = open(v[1], O_PATH | O_DIRECTORY); double secs = atof(v[4]); long n = 0, hits = 0;
    int o = open(v[3], O_RDWR);
    struct timespec t0, t; clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        linkat(AT_FDCWD, v[3], d, v[2], 0);
        unlinkat(d, v[2], 0);
        char b[8] = {0};
        if (pread(o, b, 7, 0) >= 0 && strncmp(b, "HSECRET", 7) != 0) { hits++; ftruncate(o, 0); pwrite(o, "HSECRET", 7, 0); }
        n++;
        if ((n & 1023) == 0) { clock_gettime(CLOCK_MONOTONIC, &t); if ((t.tv_sec - t0.tv_sec) + (t.tv_nsec - t0.tv_nsec) / 1e9 > secs) break; }
    }
    printf("ciclos %ld reescrituras_fuera %ld\n", n, hits); return 0;
}
