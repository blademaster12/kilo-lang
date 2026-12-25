/* maxrss PROG [ARGS...]: ejecuta PROG (stdin/stdout heredados) y escribe en stderr
   "maxrss_kb=N exit=C". Se usa porque ru_maxrss de un hijo directo de Python incluye
   la memoria de Python (Linux conserva el máximo del proceso padre al hacer exec). */
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/wait.h>
#include <sys/resource.h>
int main(int argc, char **argv) {
    if (argc < 2) return 2;
    pid_t p = fork();
    if (p < 0) return 2;
    if (p == 0) { execv(argv[1], argv + 1); _exit(127); }
    int st; struct rusage ru;
    if (wait4(p, &st, 0, &ru) < 0) return 2;
    int code = WIFEXITED(st) ? WEXITSTATUS(st) : 128 + WTERMSIG(st);
    fprintf(stderr, "maxrss_kb=%ld exit=%d\n", ru.ru_maxrss, code);
    return 0;
}
