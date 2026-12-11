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

/* The byte that the escape `\X` gives, or -1 for `\u` and unknown ones. */
static int simple_escape(char escape) {
  static const char from[] = "\"\\/bfnrt", to[] = "\"\\/\b\f\n\r\t";
  const char *at = strchr(from, escape);
  return escape != '\0' && at != NULL ? to[at - from] : -1;
}

/* The text of the string value of `"key":"`, decoded into `out`. A path
 * under a TMPDIR with a quote or a backslash arrives escaped. Only the
 * `\uXXXX` escapes below U+0800 are decoded. */
static int string_value(const char *line, const char *key, char *out,
                        size_t out_size) {
  const char *at = strstr(line, key);
  if (at == NULL) return -1;
  size_t used = 0;
  for (at += strlen(key); *at != '"'; ++at) {
    if (*at == '\0' || used + 2 >= out_size) return -1;
    if (*at != '\\') {
      out[used++] = *at;
      continue;
    }
    int c = simple_escape(*++at);
    if (c >= 0) {
      out[used++] = (char)c;
      continue;
    }
    unsigned code;
    if (*at != 'u' || sscanf(at + 1, "%4x", &code) != 1 || code >= 0x800)
      return -1;
    at += 4;
    if (code >= 0x80) {
      out[used++] = (char)(0xc0 | code >> 6);
      code = 0x80 | (code & 0x3f);
    }
    out[used++] = (char)code;
  }
  out[used] = '\0';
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
      /* The only Channel is the shm Channel; its name opens `channels`.
       * The name goes out again without escapes, so it must need none. */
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
