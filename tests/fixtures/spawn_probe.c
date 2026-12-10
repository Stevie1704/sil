/* Spawn probe for the Process spawn seam (issue #430). It prints what it got
 * from the process that started it, as `key=value` lines on stdout:
 *
 *   sigpipe  default, ignored or handled: the SIGPIPE disposition
 *   fds      the open descriptors below 1024, comma separated
 *   stdin    the first line read from stdin
 *
 * It also writes `stderr works` to stderr. Python cannot observe the SIGPIPE
 * disposition, because the interpreter sets it itself. */
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>

static const char *sigpipe_disposition(void) {
    struct sigaction current;
    if (sigaction(SIGPIPE, NULL, &current) != 0)
        return "unknown";
    if (current.sa_handler == SIG_DFL)
        return "default";
    return current.sa_handler == SIG_IGN ? "ignored" : "handled";
}

int main(void) {
    /* Read the descriptors first: stdio opens none, but keep the probe
     * independent of that. */
    int open_fds[1024];
    int count = 0;
    for (int fd = 0; fd < 1024; ++fd)
        if (fcntl(fd, F_GETFD) != -1)
            open_fds[count++] = fd;

    char line[256] = "";
    if (!fgets(line, sizeof line, stdin))
        line[0] = '\0';

    printf("sigpipe=%s\n", sigpipe_disposition());
    printf("fds=");
    for (int i = 0; i < count; ++i)
        printf(i == 0 ? "%d" : ",%d", open_fds[i]);
    printf("\nstdin=%s", line);
    fprintf(stderr, "stderr works\n");
    return 0;
}
