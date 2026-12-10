/* Send one malformed Arena output, then wait for shutdown. The C mirror of
 * tests/participants/protocol_fault.py, with the `stale` and `capacity`
 * modes. The kernel must report both as a Run failure (exit 1).
 *
 * The Step client never writes a stale `shm_seq` or an over-capacity `len`,
 * and its callbacks do not get the Arena path. Thus this fixture writes the
 * protocol lines itself, as the Python fixture does. It reads only the keys
 * it needs from the kernel's compact init line.
 */
#define _POSIX_C_SOURCE 200809L

#include <sil/arena.h>

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

/* The text of the string value of `"key":"`, copied into `out`. */
static int string_value(const char *line, const char *key, char *out,
                        size_t out_size) {
  const char *at = strstr(line, key);
  if (at == NULL) return -1;
  at += strlen(key);
  const char *end = strchr(at, '"');
  if (end == NULL || (size_t)(end - at) >= out_size) return -1;
  memcpy(out, at, (size_t)(end - at));
  out[end - at] = '\0';
  return 0;
}

int main(int argc, char **argv) {
  if (argc != 2 || (strcmp(argv[1], "stale") != 0 &&
                    strcmp(argv[1], "capacity") != 0)) {
    fputs("usage: step_client_protocol_fault stale|capacity\n", stderr);
    return 2;
  }
  int stale = strcmp(argv[1], "stale") == 0;
  char channel[256], path[4096];
  unsigned long long capacity = 0;
  sil_arena *slot0 = NULL;
  char *line = NULL;
  size_t line_size = 0;
  while (getline(&line, &line_size, stdin) > 0) {
    if (strstr(line, "\"op\":\"init\"") != NULL) {
      /* The only Channel is the shm Channel; its name opens `channels`. */
      const char *capacity_at = strstr(line, "\"shm_capacity\":");
      if (string_value(line, "\"channels\":{\"", channel, sizeof channel) ||
          string_value(line, "\"shm_path\":\"", path, sizeof path) ||
          capacity_at == NULL)
        return 1;
      capacity = strtoull(capacity_at + strlen("\"shm_capacity\":"), NULL, 10);
      int fd = open(path, O_RDWR);
      void *map = fd < 0 ? MAP_FAILED
                         : mmap(NULL, sizeof(sil_arena) + capacity,
                                PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
      if (map == MAP_FAILED) return 1;
      close(fd);
      slot0 = map;
      puts("{\"op\":\"ready\"}");
    } else if (strstr(line, "\"op\":\"step\"") != NULL) {
      /* stale: slot 0 was never written, so its seq is 0, not 1. */
      if (!stale) *slot0 = (sil_arena){1, capacity + 1};
      printf("{\"op\":\"step_done\",\"out\":[{\"ch\":\"%s\",\"shm_seq\":1}]}\n",
             channel);
    } else if (strstr(line, "\"op\":\"shutdown\"") != NULL) {
      break;
    }
    fflush(stdout);
  }
  free(line);
  return 0;
}
