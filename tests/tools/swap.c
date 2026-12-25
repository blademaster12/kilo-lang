#define _GNU_SOURCE
#include <stdio.h>
#include <fcntl.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <sys/syscall.h>
#include <linux/fs.h>
int main(int c, char **v) {
    int d = open(v[1], O_PATH | O_DIRECTORY);
    double secs = atof(v[4]); long n = 0;
    struct timespec t0, t; clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        if (syscall(SYS_renameat2, d, v[2], d, v[3], RENAME_EXCHANGE) == 0) n++;
        if ((n & 1023) == 0) { clock_gettime(CLOCK_MONOTONIC, &t); if ((t.tv_sec - t0.tv_sec) + (t.tv_nsec - t0.tv_nsec) / 1e9 > secs) break; }
    }
    printf("swaps %ld\n", n); return 0;
}
