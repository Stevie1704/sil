/* The child side of the Step protocol for C and C++ Process participants
 * (include/sil/step_client.h, docs/step-protocol.md).
 *
 * It mirrors the Python reference endpoint, sil.participant.run: inline
 * payloads, and Arena-backed Channels with protocol 1 and 2. It parses only
 * the JSON subset that the kernel writes (objects, arrays, strings, numbers,
 * booleans, null) and skips the keys it does not use, such as `schemas`.
 *
 * Each request line is parsed into a small tree. Strings and base64 payloads
 * are decoded in place in the line buffer, so the pointers that the callbacks
 * get stay valid until the next line. Arena payloads are read in the mapping.
 */
#define _POSIX_C_SOURCE 200809L

#include <sil/arena.h>
#include <sil/step_client.h>

#include <errno.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <inttypes.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* The kernel nests the init line at most four levels deep (the Schema
 * fields); this bound only stops a hostile line from using the whole stack. */
#define MAX_DEPTH 64

/* ---- growable byte buffer ---- */

typedef struct buffer {
  char *data;
  size_t len, cap;
} buffer;

static int buffer_reserve(buffer *b, size_t extra) {
  if (b->cap - b->len >= extra) return 0;
  size_t cap = b->cap ? b->cap : 256;
  while (cap - b->len < extra) {
    if (cap > SIZE_MAX / 2) return -1;
    cap *= 2;
  }
  char *data = realloc(b->data, cap);
  if (data == NULL) return -1;
  b->data = data;
  b->cap = cap;
  return 0;
}

static int buffer_append(buffer *b, const void *data, size_t size) {
  if (size == 0) return 0;
  if (buffer_reserve(b, size) != 0) return -1;
  memcpy(b->data + b->len, data, size);
  b->len += size;
  return 0;
}

static int buffer_puts(buffer *b, const char *text) {
  return buffer_append(b, text, strlen(text));
}

/* Append `text` as a JSON string literal. Bytes from 0x80 pass unchanged. */
static int buffer_json_string(buffer *b, const char *text) {
  static const char hex[] = "0123456789abcdef";
  if (buffer_puts(b, "\"") != 0) return -1;
  for (const unsigned char *c = (const unsigned char *)text; *c; ++c) {
    char escaped[7] = {'\\', 0, 0, 0, 0, 0, 0};
    switch (*c) {
      case '"': escaped[1] = '"'; break;
      case '\\': escaped[1] = '\\'; break;
      case '\b': escaped[1] = 'b'; break;
      case '\f': escaped[1] = 'f'; break;
      case '\n': escaped[1] = 'n'; break;
      case '\r': escaped[1] = 'r'; break;
      case '\t': escaped[1] = 't'; break;
      default:
        if (*c >= 0x20) {
          if (buffer_append(b, c, 1) != 0) return -1;
          continue;
        }
        memcpy(escaped + 1, "u00", 3);
        escaped[4] = hex[*c >> 4];
        escaped[5] = hex[*c & 0xf];
    }
    if (buffer_puts(b, escaped) != 0) return -1;
  }
  return buffer_puts(b, "\"");
}

/* ---- base64 (RFC 4648, standard alphabet) ---- */

static const char base64_alphabet[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static int base64_value(unsigned char c) {
  if (c >= 'A' && c <= 'Z') return c - 'A';
  if (c >= 'a' && c <= 'z') return c - 'a' + 26;
  if (c >= '0' && c <= '9') return c - '0' + 52;
  if (c == '+') return 62;
  if (c == '/') return 63;
  return -1;
}

static int buffer_base64(buffer *b, const unsigned char *data, size_t size) {
  if (buffer_reserve(b, (size + 2) / 3 * 4) != 0) return -1;
  char *out = b->data + b->len;
  for (size_t i = 0; i < size; i += 3) {
    uint32_t group = (uint32_t)data[i] << 16;
    if (i + 1 < size) group |= (uint32_t)data[i + 1] << 8;
    if (i + 2 < size) group |= data[i + 2];
    *out++ = base64_alphabet[group >> 18];
    *out++ = base64_alphabet[(group >> 12) & 63];
    *out++ = i + 1 < size ? base64_alphabet[(group >> 6) & 63] : '=';
    *out++ = i + 2 < size ? base64_alphabet[group & 63] : '=';
  }
  b->len = (size_t)(out - b->data);
  return 0;
}

/* Decode `text` in place. Padding is optional; the forms that
 * docs/step-protocol.md "Inline base64" rejects return -1. */
static int base64_decode_in_place(char *text, size_t len, size_t *size) {
  size_t padding = 0;
  while (padding < len && text[len - 1 - padding] == '=') ++padding;
  if (padding > 2 || (padding > 0 && len % 4 != 0)) return -1;
  size_t body = len - padding;
  if (body % 4 == 1) return -1;
  unsigned char *out = (unsigned char *)text;
  size_t written = 0;
  for (size_t i = 0; i < body; i += 4) {
    int values[4] = {0, 0, 0, 0};
    size_t group = body - i < 4 ? body - i : 4;
    for (size_t k = 0; k < group; ++k) {
      values[k] = base64_value((unsigned char)text[i + k]);
      if (values[k] < 0) return -1;
    }
    uint32_t bits = (uint32_t)values[0] << 18 | (uint32_t)values[1] << 12 |
                    (uint32_t)values[2] << 6 | (uint32_t)values[3];
    out[written++] = (unsigned char)(bits >> 16);
    if (group > 2) out[written++] = (unsigned char)(bits >> 8);
    if (group > 3) out[written++] = (unsigned char)bits;
  }
  *size = written;
  return 0;
}

/* ---- JSON subset ---- */

typedef enum json_kind {
  JSON_NULL,
  JSON_BOOL,
  JSON_NUMBER,
  JSON_STRING,
  JSON_ARRAY,
  JSON_OBJECT
} json_kind;

typedef struct json {
  json_kind kind;
  const char *key;     /* member name, inside an object */
  size_t key_length;   /* of `key`; more than strlen(key) if it has a NUL */
  char *string;        /* JSON_STRING, decoded and NUL-terminated in place */
  size_t length;       /* of `string` */
  bool is_u64;         /* JSON_NUMBER: a non-negative integer in uint64_t */
  uint64_t u64;
  struct json *child;  /* first element or member */
  struct json *next;
} json;

typedef struct parser {
  char *at, *end;
  int depth;
} parser;

static void json_free(json *node) {
  while (node != NULL) {
    json *next = node->next;
    json_free(node->child);
    free(node);
    node = next;
  }
}

static void skip_space(parser *p) {
  while (p->at < p->end &&
         (*p->at == ' ' || *p->at == '\t' || *p->at == '\r' || *p->at == '\n'))
    ++p->at;
}

static bool consume(parser *p, char c) {
  skip_space(p);
  if (p->at < p->end && *p->at == c) {
    ++p->at;
    return true;
  }
  return false;
}

static int hex4(parser *p, uint32_t *value) {
  if (p->end - p->at < 4) return -1;
  *value = 0;
  for (int k = 0; k < 4; ++k) {
    char c = *p->at++;
    int digit = c >= '0' && c <= '9'   ? c - '0'
                : c >= 'a' && c <= 'f' ? c - 'a' + 10
                : c >= 'A' && c <= 'F' ? c - 'A' + 10
                                       : -1;
    if (digit < 0) return -1;
    *value = *value << 4 | (uint32_t)digit;
  }
  return 0;
}

static char *put_utf8(char *out, uint32_t code) {
  if (code < 0x80) {
    *out++ = (char)code;
  } else if (code < 0x800) {
    *out++ = (char)(0xc0 | code >> 6);
    *out++ = (char)(0x80 | (code & 0x3f));
  } else if (code < 0x10000) {
    *out++ = (char)(0xe0 | code >> 12);
    *out++ = (char)(0x80 | (code >> 6 & 0x3f));
    *out++ = (char)(0x80 | (code & 0x3f));
  } else {
    *out++ = (char)(0xf0 | code >> 18);
    *out++ = (char)(0x80 | (code >> 12 & 0x3f));
    *out++ = (char)(0x80 | (code >> 6 & 0x3f));
    *out++ = (char)(0x80 | (code & 0x3f));
  }
  return out;
}

/* Parse the string at p->at (after skip_space). The decoded text is never
 * longer than its escaped form, so it is written over the line itself. */
static char *parse_string(parser *p, size_t *length) {
  if (p->at >= p->end || *p->at != '"') return NULL;
  char *start = ++p->at;
  char *out = start;
  while (p->at < p->end && *p->at != '"') {
    unsigned char c = (unsigned char)*p->at++;
    if (c < 0x20) return NULL;
    if (c != '\\') {
      *out++ = (char)c;
      continue;
    }
    if (p->at >= p->end) return NULL;
    char escape = *p->at++;
    uint32_t code;
    switch (escape) {
      case '"': *out++ = '"'; break;
      case '\\': *out++ = '\\'; break;
      case '/': *out++ = '/'; break;
      case 'b': *out++ = '\b'; break;
      case 'f': *out++ = '\f'; break;
      case 'n': *out++ = '\n'; break;
      case 'r': *out++ = '\r'; break;
      case 't': *out++ = '\t'; break;
      case 'u':
        if (hex4(p, &code) != 0 || (code >= 0xdc00 && code <= 0xdfff))
          return NULL;
        if (code >= 0xd800 && code <= 0xdbff) {
          uint32_t low;
          if (p->end - p->at < 2 || p->at[0] != '\\' || p->at[1] != 'u')
            return NULL;
          p->at += 2;
          if (hex4(p, &low) != 0 || low < 0xdc00 || low > 0xdfff) return NULL;
          code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
        }
        out = put_utf8(out, code);
        break;
      default:
        return NULL;
    }
  }
  if (p->at >= p->end) return NULL;
  ++p->at; /* the closing quote; `out` is at or before it */
  *out = '\0';
  *length = (size_t)(out - start);
  return start;
}

static bool is_digit(char c) { return c >= '0' && c <= '9'; }

static int parse_number(parser *p, json *node) {
  bool negative = p->at < p->end && *p->at == '-';
  if (negative) ++p->at;
  if (p->at >= p->end || !is_digit(*p->at)) return -1;
  bool fits = true;
  uint64_t value = 0;
  if (*p->at == '0') {
    ++p->at;
  } else {
    while (p->at < p->end && is_digit(*p->at)) {
      unsigned digit = (unsigned)(*p->at++ - '0');
      if (value > (UINT64_MAX - digit) / 10) fits = false;
      value = value * 10 + digit;
    }
  }
  bool integer = true;
  if (p->at < p->end && *p->at == '.') {
    integer = false;
    ++p->at;
    if (p->at >= p->end || !is_digit(*p->at)) return -1;
    while (p->at < p->end && is_digit(*p->at)) ++p->at;
  }
  if (p->at < p->end && (*p->at == 'e' || *p->at == 'E')) {
    integer = false;
    ++p->at;
    if (p->at < p->end && (*p->at == '+' || *p->at == '-')) ++p->at;
    if (p->at >= p->end || !is_digit(*p->at)) return -1;
    while (p->at < p->end && is_digit(*p->at)) ++p->at;
  }
  node->kind = JSON_NUMBER;
  node->is_u64 = integer && fits && (!negative || value == 0);
  node->u64 = node->is_u64 ? value : 0;
  return 0;
}

static bool consume_word(parser *p, const char *word) {
  size_t len = strlen(word);
  if ((size_t)(p->end - p->at) < len || memcmp(p->at, word, len) != 0)
    return false;
  p->at += len;
  return true;
}

static json *parse_value(parser *p);

/* Parse the elements or members up to `close`; `members` needs keys. */
static int parse_items(parser *p, json *node, char close, bool members) {
  json **tail = &node->child;
  if (consume(p, close)) return 0;
  do {
    const char *key = NULL;
    size_t length = 0;
    if (members) {
      skip_space(p);
      key = parse_string(p, &length);
      if (key == NULL || !consume(p, ':')) return -1;
    }
    json *item = parse_value(p);
    if (item == NULL) return -1;
    item->key = key;
    item->key_length = length;
    *tail = item;
    tail = &item->next;
  } while (consume(p, ','));
  return consume(p, close) ? 0 : -1;
}

static json *parse_value(parser *p) {
  skip_space(p);
  json *node = calloc(1, sizeof *node);
  if (node == NULL || p->at >= p->end || ++p->depth > MAX_DEPTH) {
    free(node);
    return NULL;
  }
  int status = 0;
  switch (*p->at) {
    case '{':
      ++p->at;
      node->kind = JSON_OBJECT;
      status = parse_items(p, node, '}', true);
      break;
    case '[':
      ++p->at;
      node->kind = JSON_ARRAY;
      status = parse_items(p, node, ']', false);
      break;
    case '"':
      node->kind = JSON_STRING;
      node->string = parse_string(p, &node->length);
      status = node->string != NULL ? 0 : -1;
      break;
    default:
      if (consume_word(p, "true") || consume_word(p, "false")) {
        node->kind = JSON_BOOL;
      } else if (consume_word(p, "null")) {
        node->kind = JSON_NULL;
      } else {
        status = parse_number(p, node);
      }
  }
  --p->depth;
  if (status != 0) {
    json_free(node);
    return NULL;
  }
  return node;
}

/* Parse one complete line; NULL if it is not one JSON value. */
static json *parse_line(char *line, size_t len) {
  parser p = {line, line + len, 0};
  json *root = parse_value(&p);
  skip_space(&p);
  if (root != NULL && p.at != p.end) {
    json_free(root);
    return NULL;
  }
  return root;
}

static json *member(const json *object, const char *key) {
  for (json *item = object->child; item != NULL; item = item->next)
    if (strcmp(item->key, key) == 0) return item;
  return NULL;
}

static const char *string_member(const json *object, const char *key) {
  json *item = member(object, key);
  return item != NULL && item->kind == JSON_STRING ? item->string : NULL;
}

static bool u64_member(const json *object, const char *key, uint64_t *value) {
  json *item = member(object, key);
  if (item == NULL || item->kind != JSON_NUMBER || !item->is_u64) return false;
  *value = item->u64;
  return true;
}

static size_t child_count(const json *node) {
  size_t n = 0;
  for (json *item = node->child; item != NULL; item = item->next) ++n;
  return n;
}

/* ---- Arenas (docs/step-protocol.md "Shared-memory payloads") ---- */

#define STEP_PROTOCOL_INDEXED_SLOTS 2

/* The mapping of one Arena-backed Channel. */
typedef struct arena {
  char *channel;
  unsigned char *map;
  size_t map_size;
  uint64_t capacity;   /* `shm_capacity`: the padded payload size of a slot */
  uint64_t slots;
  size_t stride;       /* sizeof(sil_arena) + capacity, never the Schema size */
  uint64_t seq;        /* the last `seq` this side wrote, across all slots */
  uint64_t next_slot;  /* the next free output slot of the current Step */
  bool input;          /* the kernel writes the slots; the child only reads */
} arena;

/* Map `path` as `slots` slots of `capacity` payload bytes. On failure,
 * `reason` gets the diagnostic and the return value is -1. */
static int arena_map(arena *a, const char *channel, const char *path,
                     uint64_t capacity, uint64_t slots, char *reason,
                     size_t reason_size) {
  if (slots == 0 || capacity > SIZE_MAX - sizeof(sil_arena) ||
      slots > SIZE_MAX / (sizeof(sil_arena) + capacity)) {
    snprintf(reason, reason_size,
             "channel '%s' has an Arena shape that cannot be mapped", channel);
    return -1;
  }
  size_t stride = sizeof(sil_arena) + (size_t)capacity;
  size_t size = stride * (size_t)slots;
  int fd = open(path, O_RDWR);
  struct stat file;
  if (fd >= 0 && fstat(fd, &file) == 0 && (uintmax_t)file.st_size < size) {
    /* A slot past the end of the file gives SIGBUS at its first access. */
    close(fd);
    snprintf(reason, reason_size,
             "the Arena of channel '%s' (%s) has %jd bytes, not %zu", channel,
             path, (intmax_t)file.st_size, size);
    return -1;
  }
  void *map = fd < 0 ? MAP_FAILED
                     : mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED,
                            fd, 0);
  int error = errno;
  if (fd >= 0) close(fd);
  size_t name_size = strlen(channel) + 1;
  char *name = map == MAP_FAILED ? NULL : malloc(name_size);
  if (name == NULL) {
    if (map != MAP_FAILED) munmap(map, size);
    snprintf(reason, reason_size,
             "cannot map the Arena of channel '%s' (%s): %s", channel, path,
             map == MAP_FAILED ? strerror(error) : "out of memory");
    return -1;
  }
  memcpy(name, channel, name_size);
  *a = (arena){name, map, size, capacity, slots, stride, 0, 0, false};
  return 0;
}

static void arena_unmap(arena *a) {
  munmap(a->map, a->map_size);
  free(a->channel);
}

static unsigned char *arena_slot(const arena *a, uint64_t slot) {
  return a->map + (size_t)slot * a->stride;
}

/* ---- protocol loop ---- */

struct sil_step_client {
  FILE *out;
  buffer line;     /* the current request line */
  buffer outputs;  /* the `out` items of the current Step */
  size_t output_count;
  bool in_step;
  bool initialized;
  char *reason;
  sil_step_failure failure;
  uint64_t protocol;  /* the protocol of the `ready` answer */
  arena *arenas;
  size_t arena_count;
};

static arena *find_arena(const sil_step_client *client, const char *channel) {
  for (size_t i = 0; i < client->arena_count; ++i)
    if (strcmp(client->arenas[i].channel, channel) == 0)
      return &client->arenas[i];
  return NULL;
}

/* STEP_FAILED: answer the Step with `fail`, then continue. */
typedef enum outcome { CONTINUE, DONE, PROTOCOL_ERROR, STEP_FAILED } outcome;

static outcome protocol_error(const char *format, ...) {
  va_list args;
  va_start(args, format);
  fputs("sil_step_client: ", stderr);
  vfprintf(stderr, format, args);
  fputc('\n', stderr);
  va_end(args);
  return PROTOCOL_ERROR;
}

/* Read one line without its newline. Returns 1, 0 at end of input, or -1. */
static int read_line(FILE *in, buffer *line) {
  line->len = 0;
  int c;
  while ((c = getc(in)) != EOF && c != '\n') {
    char byte = (char)c;
    if (buffer_append(line, &byte, 1) != 0) return -1;
  }
  if (ferror(in)) return -1;
  return c == EOF && line->len == 0 ? 0 : 1;
}

static outcome send_line(sil_step_client *client, const char *line,
                         size_t len) {
  if (fwrite(line, 1, len, client->out) != len ||
      fflush(client->out) != 0)
    return protocol_error("cannot write a response line");
  return CONTINUE;
}

/* Drop a reason that a callback gave but did not report with a non-zero
 * return, so that it cannot name a later failure. */
static void forget_failure(sil_step_client *client) {
  free(client->reason);
  client->reason = NULL;
  client->failure = SIL_STEP_FAIL_RUN;
}

/* Answer `fail` with the reason of the last sil_step_fail, or `fallback`. */
static outcome send_fail(sil_step_client *client, bool run_class,
                         const char *fallback) {
  buffer line = {0};
  bool failed =
      buffer_puts(&line, "{\"op\":\"fail\",") ||
      (run_class && buffer_puts(&line, "\"failure\":\"run\",")) ||
      buffer_puts(&line, "\"reason\":") ||
      buffer_json_string(&line, client->reason ? client->reason : fallback) ||
      buffer_puts(&line, "}\n");
  outcome result = !failed ? send_line(client, line.data, line.len)
                           : protocol_error("out of memory");
  free(line.data);
  forget_failure(client);
  return result;
}

/* Check the Channels of the init line into `declared` and map their Arenas
 * into `client->arenas`. After the first mapping that fails, `reason` has
 * the diagnostic and the other Arenas stay unmapped. */
static outcome map_channels(sil_step_client *client, const json *channels,
                            sil_step_channel *declared, char *reason,
                            size_t reason_size) {
  size_t i = 0;
  for (json *item = channels->child; item != NULL; item = item->next, ++i) {
    const char *schema = NULL, *direction = NULL, *transport = NULL;
    if (item->kind == JSON_OBJECT) {
      schema = string_member(item, "schema");
      direction = string_member(item, "direction");
      transport = string_member(item, "transport");
    }
    if (schema == NULL || direction == NULL ||
        (strcmp(direction, "in") != 0 && strcmp(direction, "out") != 0))
      return protocol_error("init channel '%s' needs a schema and a direction",
                            item->key);
    bool input = strcmp(direction, "in") == 0;
    if (transport != NULL && strcmp(transport, "shm") == 0) {
      const char *path = string_member(item, "shm_path");
      uint64_t capacity = 0, slots = 1;
      if (path == NULL || !u64_member(item, "shm_capacity", &capacity) ||
          (member(item, "shm_slots") != NULL &&
           !u64_member(item, "shm_slots", &slots)))
        return protocol_error("init channel '%s' uses transport shm and needs "
                              "shm_path, shm_capacity and shm_slots",
                              item->key);
      arena *a = &client->arenas[client->arena_count];
      if (reason[0] == '\0' && arena_map(a, item->key, path, capacity, slots,
                                         reason, reason_size) == 0) {
        a->input = input;
        ++client->arena_count;
      }
    }
    declared[i] = (sil_step_channel){item->key, schema,
                                     input ? SIL_STEP_IN : SIL_STEP_OUT};
  }
  return CONTINUE;
}

/* Answer the init line with `fail` (then the loop ends) or `ready`. */
static outcome answer_init(sil_step_client *client, const char *name,
                           const sil_step_channel *declared,
                           size_t channel_count, bool has_protocol,
                           const char *mapping_failure,
                           const sil_step_callbacks *callbacks) {
  if (mapping_failure[0] != '\0') {
    /* The kernel made the Arena file before the child started, so a mapping
     * that fails is a Run failure, not a Manifest error. */
    outcome result = send_fail(client, true, mapping_failure);
    return result == CONTINUE ? DONE : result;
  }
  if (callbacks->on_init != NULL &&
      callbacks->on_init(client, name, declared, channel_count,
                         callbacks->user) != 0) {
    outcome result = send_fail(client, client->failure == SIL_STEP_FAIL_RUN,
                               "on_init failed");
    return result == CONTINUE ? DONE : result;
  }
  /* Like the Python endpoint: name the protocol only if the init did. */
  char ready[64];
  int len = has_protocol
                ? snprintf(ready, sizeof ready,
                           "{\"op\":\"ready\",\"protocol\":%u}\n",
                           (unsigned)client->protocol)
                : snprintf(ready, sizeof ready, "{\"op\":\"ready\"}\n");
  client->initialized = true;
  return send_line(client, ready, (size_t)len);
}

static outcome handle_init(sil_step_client *client, const json *request,
                           const sil_step_callbacks *callbacks) {
  if (client->initialized) return protocol_error("a second init line");
  const char *name = string_member(request, "name");
  json *channels = member(request, "channels");
  if (name == NULL || channels == NULL || channels->kind != JSON_OBJECT)
    return protocol_error("init needs a string name and a channels object");

  for (json *item = channels->child; item != NULL; item = item->next) {
    if (strlen(item->key) == item->key_length) continue;
    /* A Manifest error: this client cannot honour such a contract. */
    char reason[512];
    snprintf(reason, sizeof reason,
             "channel '%s' has a NUL byte in its name; the Step client gives "
             "Channel names as C strings",
             item->key);
    outcome result = send_fail(client, false, reason);
    return result == CONTINUE ? DONE : result;
  }
  size_t channel_count = child_count(channels);
  sil_step_channel *declared =
      calloc(channel_count ? channel_count : 1, sizeof *declared);
  client->arenas = calloc(channel_count ? channel_count : 1,
                          sizeof *client->arenas);
  if (declared == NULL || client->arenas == NULL) {
    free(declared);
    return protocol_error("out of memory");
  }
  char mapping_failure[512] = "";
  outcome result = map_channels(client, channels, declared, mapping_failure,
                                sizeof mapping_failure);
  if (result == CONTINUE) {
    uint64_t offered = 0;
    bool has_protocol = u64_member(request, "protocol", &offered);
    client->protocol = has_protocol && offered >= STEP_PROTOCOL_INDEXED_SLOTS
                           ? STEP_PROTOCOL_INDEXED_SLOTS
                           : 1;
    result = answer_init(client, name, declared, channel_count, has_protocol,
                         mapping_failure, callbacks);
  }
  free(declared);
  return result;
}

/* Read one Arena input. A slot that does not hold this Message is a Run
 * failure: the reason goes to `client` and the return value is -1. */
static int read_arena_input(sil_step_client *client, const arena *a,
                            uint64_t seq, uint64_t slot,
                            sil_step_input *input) {
  char reason[256];
  if (slot >= a->slots) {
    snprintf(reason, sizeof reason, "arena slot %llu out of range",
             (unsigned long long)slot);
  } else {
    sil_arena header;
    memcpy(&header, arena_slot(a, slot), sizeof header);
    if (header.seq != seq) {
      snprintf(reason, sizeof reason,
               "stale arena slot %llu (expected seq %llu, got %llu)",
               (unsigned long long)slot, (unsigned long long)seq,
               (unsigned long long)header.seq);
    } else if (header.len > a->capacity) {
      snprintf(reason, sizeof reason, "arena len exceeds capacity");
    } else {
      input->data = arena_slot(a, slot) + sizeof header;
      input->size = (size_t)header.len;
      return 0;
    }
  }
  sil_step_fail(client, SIL_STEP_FAIL_RUN, reason);
  return -1;
}

/* Check and decode the `in` array into `inputs` (child_count(in) entries).
 * Each Message has its own representation: `shm_seq` (with `shm_slot`;
 * absent means 0) or inline `data`. An Arena slot that does not hold its Message
 * gives STEP_FAILED, with the reason in `client`. */
static outcome decode_inputs(sil_step_client *client, const json *in,
                             sil_step_input *inputs) {
  size_t i = 0;
  for (json *item = in->child; item != NULL; item = item->next, ++i) {
    json *data = item->kind == JSON_OBJECT ? member(item, "data") : NULL;
    const char *channel =
        item->kind == JSON_OBJECT ? string_member(item, "ch") : NULL;
    if (channel == NULL || !u64_member(item, "t", &inputs[i].publish_ns))
      return protocol_error("step input %zu needs ch and t", i);
    inputs[i].channel = channel;
    if (member(item, "shm_seq") != NULL) {
      const arena *a = find_arena(client, channel);
      uint64_t seq = 0, slot = 0;
      if (a == NULL || !u64_member(item, "shm_seq", &seq) ||
          (member(item, "shm_slot") != NULL &&
           !u64_member(item, "shm_slot", &slot)))
        return protocol_error("step input %zu on channel '%s' needs an Arena "
                              "and unsigned integers shm_seq and shm_slot",
                              i, channel);
      if (read_arena_input(client, a, seq, slot, &inputs[i]) != 0)
        return STEP_FAILED;
      continue;
    }
    if (data == NULL || data->kind != JSON_STRING)
      return protocol_error("step input %zu needs data or shm_seq", i);
    if (base64_decode_in_place(data->string, data->length, &inputs[i].size))
      return protocol_error("step input %zu on channel '%s' is not base64", i,
                            channel);
    inputs[i].data = (const uint8_t *)data->string;
  }
  return CONTINUE;
}

static outcome handle_step(sil_step_client *client, const json *request,
                           const sil_step_callbacks *callbacks) {
  if (!client->initialized) return protocol_error("a step line before init");
  uint64_t t = 0, dt = 0;
  json *in = member(request, "in");
  if (!u64_member(request, "t", &t) || !u64_member(request, "dt", &dt) ||
      in == NULL || in->kind != JSON_ARRAY)
    return protocol_error("step needs unsigned integers t and dt and an in "
                          "array");
  size_t input_count = child_count(in);
  sil_step_input *inputs =
      calloc(input_count ? input_count : 1, sizeof *inputs);
  if (inputs == NULL) return protocol_error("out of memory");
  outcome result = decode_inputs(client, in, inputs);
  if (result != CONTINUE) {
    free(inputs);
    return result == STEP_FAILED ? send_fail(client, false, "step failed")
                                 : result;
  }

  for (size_t k = 0; k < client->arena_count; ++k)
    client->arenas[k].next_slot = 0;
  client->outputs.len = 0;
  client->output_count = 0;
  client->in_step = true;
  forget_failure(client);
  int status = callbacks->on_step == NULL
                   ? 0
                   : callbacks->on_step(client, t, dt, inputs, input_count,
                                        callbacks->user);
  client->in_step = false;
  free(inputs);
  if (status != 0) return send_fail(client, false, "on_step failed");

  buffer line = {0};
  bool failed = buffer_puts(&line, "{\"op\":\"step_done\",\"out\":[") ||
                buffer_append(&line, client->outputs.data,
                              client->outputs.len) ||
                buffer_puts(&line, "]}\n");
  result = !failed ? send_line(client, line.data, line.len)
                   : protocol_error("out of memory");
  free(line.data);
  return result;
}

static outcome handle_line(sil_step_client *client,
                           const sil_step_callbacks *callbacks) {
  json *request = parse_line(client->line.data, client->line.len);
  if (request == NULL || request->kind != JSON_OBJECT) {
    json_free(request);
    return protocol_error("a request line that is not a JSON object");
  }
  const char *op = string_member(request, "op");
  outcome result;
  if (op == NULL) {
    result = protocol_error("a request line without a string op");
  } else if (strcmp(op, "init") == 0) {
    result = handle_init(client, request, callbacks);
  } else if (strcmp(op, "step") == 0) {
    result = handle_step(client, request, callbacks);
  } else if (strcmp(op, "shutdown") == 0) {
    result = DONE;
  } else {
    result = protocol_error("an unknown op '%s'", op);
  }
  json_free(request);
  return result;
}

int sil_step_run(FILE *in, FILE *out, const sil_step_callbacks *callbacks) {
  static const sil_step_callbacks none = {NULL, NULL, NULL};
  /* Like the Python endpoint: only a deliberate rejection at `init` is a
   * Manifest error, so an on_init failure without a class is a Run failure. */
  sil_step_client client = {.out = out, .failure = SIL_STEP_FAIL_RUN};
  outcome result = CONTINUE;
  while (result == CONTINUE) {
    int read = read_line(in, &client.line);
    if (read < 0) {
      result = protocol_error("cannot read a request line");
    } else if (read == 0) {
      result = protocol_error("end of input before shutdown");
    } else {
      result = handle_line(&client, callbacks ? callbacks : &none);
    }
  }
  free(client.line.data);
  free(client.outputs.data);
  free(client.reason);
  for (size_t i = 0; i < client.arena_count; ++i)
    arena_unmap(&client.arenas[i]);
  free(client.arenas);
  return result == DONE ? 0 : 1;
}

/* The output slots of `a` in one Step. Under protocol 1 an `out` item has
 * no `shm_slot`, which means slot 0, so only slot 0 is usable. */
static uint64_t output_slots(const sil_step_client *client, const arena *a) {
  return client->protocol >= STEP_PROTOCOL_INDEXED_SLOTS ? a->slots : 1;
}

/* Write one output into the next free slot of `a` and append the rest of
 * its `out` item. The first output_slots() Messages of a Channel in a Step
 * use the slots in order; `shm_slot` goes on the wire only under
 * protocol 2. */
static int publish_to_arena(sil_step_client *client, arena *a,
                            const void *data, size_t size) {
  if (size > a->capacity) {
    sil_step_fail(client, SIL_STEP_FAIL_RUN, "payload exceeds arena capacity");
    return -1;
  }
  uint64_t slot = a->next_slot;
  char wire[64];
  if (client->protocol >= STEP_PROTOCOL_INDEXED_SLOTS)
    snprintf(wire, sizeof wire, ",\"shm_slot\":%llu,\"shm_seq\":%llu}",
             (unsigned long long)slot, (unsigned long long)(a->seq + 1));
  else
    snprintf(wire, sizeof wire, ",\"shm_seq\":%llu}",
             (unsigned long long)(a->seq + 1));
  if (buffer_puts(&client->outputs, wire) != 0) return -1;
  sil_arena header = {++a->seq, size};
  unsigned char *at = arena_slot(a, slot);
  if (size != 0) memcpy(at + sizeof header, data, size);
  memcpy(at, &header, sizeof header);
  ++a->next_slot;
  return 0;
}

int sil_step_publish(sil_step_client *client, const char *channel,
                     const void *data, size_t size) {
  if (client == NULL || !client->in_step || channel == NULL ||
      (data == NULL && size != 0))
    return -1;
  arena *a = find_arena(client, channel);
  if (a != NULL && a->input) {
    char reason[256];
    snprintf(reason, sizeof reason, "channel '%s' is an input", channel);
    sil_step_fail(client, SIL_STEP_FAIL_RUN, reason);
    return -1;
  }
  buffer *b = &client->outputs;
  size_t before = b->len;
  bool failed = (client->output_count && buffer_puts(b, ",")) ||
                buffer_puts(b, "{\"ch\":") || buffer_json_string(b, channel);
  if (!failed && a != NULL && a->next_slot < output_slots(client, a)) {
    failed = publish_to_arena(client, a, data, size) != 0;
  } else {
    failed = failed || buffer_puts(b, ",\"data\":\"") ||
             buffer_base64(b, data, size) || buffer_puts(b, "\"}");
  }
  if (failed) {
    b->len = before;
    return -1;
  }
  ++client->output_count;
  return 0;
}

void sil_step_fail(sil_step_client *client, sil_step_failure failure,
                   const char *reason) {
  if (client == NULL) return;
  client->failure = failure;
  free(client->reason);
  client->reason = NULL;
  if (reason != NULL) {
    size_t size = strlen(reason) + 1;
    client->reason = malloc(size);
    if (client->reason != NULL) memcpy(client->reason, reason, size);
  }
}
