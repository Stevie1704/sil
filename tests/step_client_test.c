/* The Step client's line handling, without a Run (issues #444 and #445).
 *
 * The Run-level conformance cases are in tests/test_step_protocol.py. This
 * test covers what a Run cannot easily show: base64 at each length of a
 * group, unknown keys, escaped strings, times above 2^53, the rejection
 * of malformed lines, the Arena slot stride for a Schema size that is not a
 * multiple of 8, and Arena inputs that the kernel never writes. Each case
 * feeds lines to sil_step_run and compares the exact response lines.
 */
#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE /* mkdtemp in <unistd.h> on macOS */

#include <sil/arena.h>
#include <sil/step_client.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int failures;

#define CHECK(cond)                                              \
  do {                                                           \
    if (!(cond)) {                                               \
      fprintf(stderr, "%s:%d: CHECK(%s)\n", __FILE__, __LINE__, \
              #cond);                                            \
      ++failures;                                                \
    }                                                            \
  } while (0)

#define INIT_X_Y                                                        \
  "{\"op\":\"init\",\"name\":\"p\",\"protocol\":1,\"channels\":{"      \
  "\"x\":{\"schema\":\"S\",\"direction\":\"in\"},"                     \
  "\"y\":{\"schema\":\"S\",\"direction\":\"out\"}},\"schemas\":{}}\n"
#define READY "{\"op\":\"ready\",\"protocol\":1}\n"
#define SHUTDOWN "{\"op\":\"shutdown\"}\n"

/* What the callbacks saw, for the checks after the loop. */
struct seen {
  char name[64];
  char channels[256];
  size_t channel_count;
  uint64_t t, dt;
  uint64_t publish_ns[8];
  unsigned char bytes[128];
  size_t size;
  size_t input_count;
  int steps;
  sil_step_failure init_failure;
  int fail_init;
};

static int record_init(sil_step_client *client, const char *name,
                       const sil_step_channel *channels, size_t count,
                       void *user) {
  struct seen *seen = user;
  snprintf(seen->name, sizeof seen->name, "%s", name);
  seen->channel_count = count;
  for (size_t i = 0; i < count; ++i) {
    size_t used = strlen(seen->channels);
    snprintf(seen->channels + used, sizeof seen->channels - used, "%s:%s:%s;",
             channels[i].name, channels[i].schema,
             channels[i].direction == SIL_STEP_IN ? "in" : "out");
  }
  if (seen->fail_init) {
    sil_step_fail(client, seen->init_failure, "init \"refused\"");
    return 1;
  }
  return 0;
}

/* Record the inputs, then publish each payload again on `y`. */
static int echo_step(sil_step_client *client, uint64_t t, uint64_t dt,
                     const sil_step_input *inputs, size_t count, void *user) {
  struct seen *seen = user;
  seen->t = t;
  seen->dt = dt;
  seen->input_count = count;
  seen->size = 0;
  ++seen->steps;
  for (size_t i = 0; i < count; ++i) {
    if (i < 8) seen->publish_ns[i] = inputs[i].publish_ns;
    if (seen->size + inputs[i].size <= sizeof seen->bytes) {
      memcpy(seen->bytes + seen->size, inputs[i].data, inputs[i].size);
      seen->size += inputs[i].size;
    }
    if (sil_step_publish(client, "y", inputs[i].data, inputs[i].size) != 0)
      return 1;
  }
  return 0;
}

/* Feed `lines` to the loop. The response lines go to `out` (a buffer of
 * `out_size` bytes); the return value is the loop's. */
static int run_callbacks(const char *lines, const sil_step_callbacks *callbacks,
                         char *out, size_t out_size) {
  FILE *in = tmpfile();
  FILE *response = tmpfile();
  if (in == NULL || response == NULL) {
    perror("tmpfile");
    exit(2);
  }
  fputs(lines, in);
  rewind(in);
  int code = sil_step_run(in, response, callbacks);
  rewind(response);
  size_t used = fread(out, 1, out_size - 1, response);
  out[used] = '\0';
  fclose(in);
  fclose(response);
  return code;
}

static int run_lines(const char *lines, struct seen *seen, char *out,
                     size_t out_size) {
  sil_step_callbacks callbacks = {record_init, echo_step, seen};
  return run_callbacks(lines, &callbacks, out, out_size);
}

static void test_base64_round_trips_each_group_length(void) {
  /* RFC 4648 section 10 test vectors: "", "f", "fo", "foo", "foob", "fooba". */
  static const char *const plain[] = {"", "f", "fo", "foo", "foob", "fooba"};
  static const char *const padded[] = {"",         "Zg==", "Zm8=",
                                       "Zm9v",     "Zm9vYg==", "Zm9vYmE="};
  static const char *const unpadded[] = {"",     "Zg",     "Zm8",
                                         "Zm9v", "Zm9vYg", "Zm9vYmE"};
  for (int n = 0; n < 6; ++n) {
    for (int form = 0; form < 2; ++form) {
      char lines[512], expected[256], out[512];
      snprintf(lines, sizeof lines,
               INIT_X_Y
               "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":[{\"ch\":\"x\","
               "\"t\":0,\"data\":\"%s\"}]}\n" SHUTDOWN,
               form == 0 ? padded[n] : unpadded[n]);
      snprintf(expected, sizeof expected,
               READY "{\"op\":\"step_done\",\"out\":[{\"ch\":\"y\","
                     "\"data\":\"%s\"}]}\n",
               padded[n]);
      struct seen seen = {0};
      CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
      CHECK(seen.size == strlen(plain[n]));
      CHECK(memcmp(seen.bytes, plain[n], seen.size) == 0);
      CHECK(strcmp(out, expected) == 0);
    }
  }
}

static void test_unknown_keys_are_skipped(void) {
  const char *lines =
      "{\"future\":[1,-2.5e3,{\"a\":null,\"b\":true,\"c\":false}],"
      "\"op\":\"init\",\"name\":\"p\",\"protocol\":1,"
      "\"channels\":{\"x\":{\"schema\":\"S\",\"direction\":\"in\","
      "\"note\":{\"deep\":[[],{}]}}},"
      "\"schemas\":{\"S\":{\"fields\":[{\"name\":\"v\",\"type\":\"u8\","
      "\"count\":4}]}}}\n"
      "{\"op\":\"step\",\"extra\":\"\\u0041\",\"t\":5,\"dt\":10,"
      "\"in\":[{\"ch\":\"x\",\"t\":1,\"data\":\"AQ==\",\"z\":0}]}\n" SHUTDOWN;
  struct seen seen = {0};
  char out[512];
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(strcmp(seen.channels, "x:S:in;") == 0);
  CHECK(seen.t == 5 && seen.dt == 10);
  CHECK(seen.size == 1 && seen.bytes[0] == 1);
  CHECK(strcmp(out, READY "{\"op\":\"step_done\",\"out\":[{\"ch\":\"y\","
                          "\"data\":\"AQ==\"}]}\n") == 0);
}

static void test_escaped_strings_decode_and_encode_again(void) {
  /* The name and the Channel use escapes; the Channel goes out again. */
  const char *lines =
      "{\"op\":\"init\",\"name\":\"a\\\"b\\\\c\\/\\u00e9\\ud83d\\ude00\","
      "\"protocol\":1,\"channels\":{\"q\\\"\\n\":{\"schema\":\"S\","
      "\"direction\":\"in\"}},\"schemas\":{}}\n"
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"q\\\"\\n\","
      "\"t\":0,\"data\":\"\"}]}\n" SHUTDOWN;
  struct seen seen = {0};
  char out[512];
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(strcmp(seen.name, "a\"b\\c/\xc3\xa9\xf0\x9f\x98\x80") == 0);
  CHECK(strcmp(seen.channels, "q\"\n:S:in;") == 0);
  CHECK(strcmp(out, READY "{\"op\":\"step_done\",\"out\":[{\"ch\":\"y\","
                          "\"data\":\"\"}]}\n") == 0);
}

static void test_times_above_2_to_the_53_stay_exact(void) {
  const char *lines =
      INIT_X_Y
      "{\"op\":\"step\",\"t\":9007199254740993,\"dt\":18446744073709551615,"
      "\"in\":[{\"ch\":\"x\",\"t\":9007199254740993,\"data\":\"\"}]}\n"
      SHUTDOWN;
  struct seen seen = {0};
  char out[512];
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(seen.t == 9007199254740993ull);
  CHECK(seen.dt == 18446744073709551615ull);
  CHECK(seen.publish_ns[0] == 9007199254740993ull);
}

static void test_malformed_lines_end_the_loop_without_output(void) {
  static const char *const steps[] = {
      "not json\n",
      "{\"op\":\"step\",\"t\":0\n",
      "{\"op\":1}\n",
      "{\"op\":\"shutdown\"} x\n",
      "[\"op\",\"step\"]\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[]}{}\n",
      "{\"op\":\"step\",\"dt\":1,\"in\":[]}\n",
      "{\"op\":\"step\",\"t\":-1,\"dt\":1,\"in\":[]}\n",
      "{\"op\":\"step\",\"t\":1.5,\"dt\":1,\"in\":[]}\n",
      "{\"op\":\"step\",\"t\":18446744073709551616,\"dt\":1,\"in\":[]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":{}}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"x\",\"t\":0}]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"x\",\"t\":0,"
      "\"data\":\"QQ=Q\"}]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"x\",\"t\":0,"
      "\"data\":\"QUFBQ\"}]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"x\",\"t\":0,"
      "\"data\":\"Q===\"}]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[{\"ch\":\"x\",\"t\":0,"
      "\"data\":\"QUFB=junk\"}]}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[],\"x\":\"\\q\"}\n",
      "{\"op\":\"step\",\"t\":0,\"dt\":1,\"in\":[],\"x\":\"\x01\"}\n",
      "{\"op\":\"launch\"}\n",
      "",
  };
  for (size_t i = 0; i < sizeof steps / sizeof *steps; ++i) {
    char lines[512], out[512];
    snprintf(lines, sizeof lines, INIT_X_Y "%s", steps[i]);
    struct seen seen = {0};
    int code = run_lines(lines, &seen, out, sizeof out);
    if (code == 0 || strcmp(out, READY) != 0 || seen.steps != 0)
      fprintf(stderr, "malformed case %zu was accepted\n", i);
    CHECK(code != 0);
    CHECK(strcmp(out, READY) == 0);
    CHECK(seen.steps == 0);
  }
}

/* A 44-byte Schema: the kernel pads `shm_capacity` to 48, so the stride is
 * 16 + 48 = 64, not 16 + 44 = 60 (docs/step-protocol.md). */
#define SCHEMA_SIZE 44
#define CAPACITY 48
#define STRIDE (16 + CAPACITY)
#define SLOTS 2

/* Two Arena files of SLOTS slots, `x` (in) and `y` (out), in a temporary
 * directory. */
struct arenas {
  char dir[64], x[96], y[96];
  unsigned char x_bytes[SLOTS * STRIDE];
};

static void arenas_create(struct arenas *a) {
  snprintf(a->dir, sizeof a->dir, "/tmp/sil_step_client_XXXXXX");
  if (mkdtemp(a->dir) == NULL) {
    perror("mkdtemp");
    exit(2);
  }
  snprintf(a->x, sizeof a->x, "%s/x", a->dir);
  snprintf(a->y, sizeof a->y, "%s/y", a->dir);
  static const unsigned char zero[SLOTS * STRIDE];
  FILE *y = fopen(a->y, "wb");
  FILE *x = fopen(a->x, "wb");
  if (x == NULL || y == NULL || fwrite(zero, 1, sizeof zero, y) != sizeof zero ||
      fwrite(a->x_bytes, 1, sizeof a->x_bytes, x) != sizeof a->x_bytes) {
    perror("arena file");
    exit(2);
  }
  fclose(x);
  fclose(y);
}

static void arenas_remove(struct arenas *a) {
  remove(a->x);
  remove(a->y);
  remove(a->dir);
}

/* Write one input slot of `x` before the Run: header and SCHEMA_SIZE bytes
 * of `fill`. */
static void put_input(struct arenas *a, int slot, uint64_t seq, uint64_t len,
                      unsigned char fill) {
  sil_arena header = {seq, len};
  memcpy(a->x_bytes + slot * STRIDE, &header, sizeof header);
  memset(a->x_bytes + slot * STRIDE + sizeof header, fill, SCHEMA_SIZE);
}

static void init_with_arenas(char *lines, size_t size, const struct arenas *a,
                             int protocol, const char *step) {
  snprintf(lines, size,
           "{\"op\":\"init\",\"name\":\"p\",\"protocol\":%d,\"channels\":{"
           "\"x\":{\"schema\":\"S\",\"direction\":\"in\",\"transport\":\"shm\","
           "\"shm_path\":\"%s\",\"shm_capacity\":%d,\"shm_slots\":%d},"
           "\"y\":{\"schema\":\"S\",\"direction\":\"out\",\"transport\":\"shm\","
           "\"shm_path\":\"%s\",\"shm_capacity\":%d,\"shm_slots\":%d}},"
           "\"schemas\":{}}\n%s" SHUTDOWN,
           protocol, a->x, CAPACITY, SLOTS, a->y, CAPACITY, SLOTS, step);
}

static void test_arena_slots_stride_by_the_padded_capacity(void) {
  struct arenas a = {0};
  put_input(&a, 0, 6, SCHEMA_SIZE, 0xa0);
  put_input(&a, 1, 7, SCHEMA_SIZE, 0xa1);
  arenas_create(&a);
  char lines[2048], out[1024];
  /* Two Arena inputs, then one inline input. The echo publishes three
   * Messages on `y`: two fill the slots, the third falls back to inline. */
  init_with_arenas(
      lines, sizeof lines, &a, 2,
      "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":["
      "{\"ch\":\"x\",\"t\":0,\"shm_seq\":6},"
      "{\"ch\":\"x\",\"t\":1,\"shm_slot\":1,\"shm_seq\":7},"
      "{\"ch\":\"x\",\"t\":2,\"data\":\"AQ==\"}]}\n");
  struct seen seen = {0};
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(strcmp(out, "{\"op\":\"ready\",\"protocol\":2}\n"
                    "{\"op\":\"step_done\",\"out\":["
                    "{\"ch\":\"y\",\"shm_slot\":0,\"shm_seq\":1},"
                    "{\"ch\":\"y\",\"shm_slot\":1,\"shm_seq\":2},"
                    "{\"ch\":\"y\",\"data\":\"AQ==\"}]}\n") == 0);
  CHECK(seen.size == 2 * SCHEMA_SIZE + 1);
  CHECK(seen.bytes[0] == 0xa0 && seen.bytes[SCHEMA_SIZE] == 0xa1);
  CHECK(seen.bytes[2 * SCHEMA_SIZE] == 1);

  unsigned char y[SLOTS * STRIDE];
  FILE *file = fopen(a.y, "rb");
  CHECK(file != NULL && fread(y, 1, sizeof y, file) == sizeof y);
  if (file != NULL) fclose(file);
  sil_arena header;
  memcpy(&header, y + STRIDE, sizeof header);
  CHECK(header.seq == 2 && header.len == SCHEMA_SIZE);
  CHECK(y[STRIDE + 16] == 0xa1 && y[STRIDE + 16 + SCHEMA_SIZE - 1] == 0xa1);
  memcpy(&header, y, sizeof header);
  CHECK(header.seq == 1 && header.len == SCHEMA_SIZE && y[16] == 0xa0);
  arenas_remove(&a);
}

static void test_protocol_one_writes_no_slot_index(void) {
  struct arenas a = {0};
  put_input(&a, 0, 3, SCHEMA_SIZE, 0xb0);
  arenas_create(&a);
  char lines[2048], out[1024];
  init_with_arenas(lines, sizeof lines, &a, 1,
                   "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":["
                   "{\"ch\":\"x\",\"t\":0,\"shm_seq\":3}]}\n");
  struct seen seen = {0};
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(strcmp(out, READY "{\"op\":\"step_done\",\"out\":["
                          "{\"ch\":\"y\",\"shm_seq\":1}]}\n") == 0);
  arenas_remove(&a);
}

/* Under protocol 1 an `out` item has no `shm_slot`, which means slot 0. So
 * the client uses only slot 0 and then inline (docs/step-protocol.md), also
 * when the Arena has more slots (issue #463). */
static void test_protocol_one_uses_only_slot_zero_of_a_multislot_arena(void) {
  struct arenas a = {0};
  put_input(&a, 0, 3, SCHEMA_SIZE, 0xd0);
  arenas_create(&a);
  char lines[2048], out[1024];
  init_with_arenas(lines, sizeof lines, &a, 1,
                   "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":["
                   "{\"ch\":\"x\",\"t\":0,\"shm_seq\":3},"
                   "{\"ch\":\"x\",\"t\":1,\"data\":\"AQ==\"}]}\n");
  struct seen seen = {0};
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  CHECK(strcmp(out, READY "{\"op\":\"step_done\",\"out\":["
                          "{\"ch\":\"y\",\"shm_seq\":1},"
                          "{\"ch\":\"y\",\"data\":\"AQ==\"}]}\n") == 0);
  unsigned char y[SLOTS * STRIDE];
  static const unsigned char zero[STRIDE];
  FILE *file = fopen(a.y, "rb");
  CHECK(file != NULL && fread(y, 1, sizeof y, file) == sizeof y);
  if (file != NULL) fclose(file);
  CHECK(memcmp(y + STRIDE, zero, STRIDE) == 0);
  arenas_remove(&a);
}

static void test_arena_inputs_that_do_not_hold_their_message_fail(void) {
  static const struct {
    int slot;
    uint64_t header_len;
    const char *item, *reason;
  } cases[] = {
      {0, SCHEMA_SIZE, "\"shm_seq\":5",
       "stale arena slot 0 (expected seq 5, got 6)"},
      {1, CAPACITY + 1, "\"shm_slot\":1,\"shm_seq\":6",
       "arena len exceeds capacity"},
      {0, SCHEMA_SIZE, "\"shm_slot\":2,\"shm_seq\":6",
       "arena slot 2 out of range"},
  };
  for (size_t i = 0; i < sizeof cases / sizeof *cases; ++i) {
    struct arenas a = {0};
    put_input(&a, cases[i].slot, 6, cases[i].header_len, 0);
    arenas_create(&a);
    char step[256], lines[2048], out[1024], expected[256];
    snprintf(step, sizeof step,
             "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":["
             "{\"ch\":\"x\",\"t\":0,%s}]}\n",
             cases[i].item);
    init_with_arenas(lines, sizeof lines, &a, 2, step);
    snprintf(expected, sizeof expected,
             "{\"op\":\"ready\",\"protocol\":2}\n"
             "{\"op\":\"fail\",\"reason\":\"%s\"}\n",
             cases[i].reason);
    struct seen seen = {0};
    CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
    CHECK(seen.steps == 0);
    if (strcmp(out, expected) != 0)
      fprintf(stderr, "arena fault case %zu answered:\n%s", i, out);
    CHECK(strcmp(out, expected) == 0);
    arenas_remove(&a);
  }
}

/* A short Arena file would give SIGBUS at the first access to a slot past
 * its end; the client answers `init` with a Run failure instead. */
static void test_an_arena_file_shorter_than_its_slots_fails_init(void) {
  struct arenas a = {0};
  arenas_create(&a);
  if (truncate(a.x, STRIDE) != 0) perror("truncate");
  char lines[2048], out[1024], expected[512];
  init_with_arenas(lines, sizeof lines, &a, 2, "");
  snprintf(expected, sizeof expected,
           "{\"op\":\"fail\",\"failure\":\"run\",\"reason\":\"the Arena of "
           "channel 'x' (%s) has %d bytes, not %d\"}\n",
           a.x, STRIDE, SLOTS * STRIDE);
  struct seen seen = {0};
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  if (strcmp(out, expected) != 0) fprintf(stderr, "answered:\n%s", out);
  CHECK(strcmp(out, expected) == 0);
  CHECK(seen.channel_count == 0);
  arenas_remove(&a);
}

static int publish_on_x(sil_step_client *client, uint64_t t, uint64_t dt,
                        const sil_step_input *inputs, size_t count,
                        void *user) {
  (void)t, (void)dt, (void)inputs, (void)count, (void)user;
  static const unsigned char payload[SCHEMA_SIZE] = {0xee};
  return sil_step_publish(client, "x", payload, sizeof payload) != 0;
}

/* The Arena of an input Channel holds what the kernel writes. */
static void test_publish_on_an_input_arena_fails_the_step(void) {
  struct arenas a = {0};
  put_input(&a, 0, 4, SCHEMA_SIZE, 0xc0);
  arenas_create(&a);
  char lines[2048], out[1024];
  init_with_arenas(lines, sizeof lines, &a, 2,
                   "{\"op\":\"step\",\"t\":0,\"dt\":10,\"in\":[]}\n");
  sil_step_callbacks callbacks = {NULL, publish_on_x, NULL};
  CHECK(run_callbacks(lines, &callbacks, out, sizeof out) == 0);
  CHECK(strcmp(out, "{\"op\":\"ready\",\"protocol\":2}\n"
                    "{\"op\":\"fail\",\"reason\":"
                    "\"channel 'x' is an input\"}\n") == 0);
  unsigned char x[SLOTS * STRIDE];
  FILE *file = fopen(a.x, "rb");
  CHECK(file != NULL && fread(x, 1, sizeof x, file) == sizeof x);
  if (file != NULL) fclose(file);
  CHECK(memcmp(x, a.x_bytes, sizeof x) == 0);
  arenas_remove(&a);
}

static void test_init_failure_keeps_its_class_and_reason(void) {
  char out[512];
  struct seen manifest = {.fail_init = 1,
                          .init_failure = SIL_STEP_FAIL_MANIFEST};
  CHECK(run_lines(INIT_X_Y SHUTDOWN, &manifest, out, sizeof out) == 0);
  CHECK(strcmp(out, "{\"op\":\"fail\","
                    "\"reason\":\"init \\\"refused\\\"\"}\n") == 0);

  struct seen run = {.fail_init = 1, .init_failure = SIL_STEP_FAIL_RUN};
  CHECK(run_lines(INIT_X_Y SHUTDOWN, &run, out, sizeof out) == 0);
  CHECK(strcmp(out, "{\"op\":\"fail\",\"failure\":\"run\","
                    "\"reason\":\"init \\\"refused\\\"\"}\n") == 0);
}

static int fail_init_silently(sil_step_client *client, const char *name,
                              const sil_step_channel *channels, size_t count,
                              void *user) {
  (void)client, (void)name, (void)channels, (void)count, (void)user;
  return 1;
}

/* Like the Python endpoint: only a deliberate rejection is a Manifest
 * error. */
static void test_init_failure_without_a_class_is_a_run_failure(void) {
  sil_step_callbacks callbacks = {fail_init_silently, NULL, NULL};
  char out[256];
  CHECK(run_callbacks(INIT_X_Y SHUTDOWN, &callbacks, out, sizeof out) == 0);
  CHECK(strcmp(out, "{\"op\":\"fail\",\"failure\":\"run\","
                    "\"reason\":\"on_init failed\"}\n") == 0);
}

/* The API gives Channel names as C strings. A name with a NUL byte would
 * arrive truncated, so the client refuses the init line (issue #463). */
static void test_a_channel_name_with_a_nul_byte_is_refused_at_init(void) {
  const char *lines =
      "{\"op\":\"init\",\"name\":\"p\",\"protocol\":1,\"channels\":{"
      "\"y\\u0000z\":{\"schema\":\"S\",\"direction\":\"out\"}},"
      "\"schemas\":{}}\n" SHUTDOWN;
  /* A `fail` without `failure: run` is a Manifest error. */
  const char *expected =
      "{\"op\":\"fail\",\"reason\":\"channel 'y' has a NUL byte in its "
      "name; the Step client gives Channel names as C strings\"}\n";
  struct seen seen = {0};
  char out[512];
  CHECK(run_lines(lines, &seen, out, sizeof out) == 0);
  if (strcmp(out, expected) != 0) fprintf(stderr, "answered:\n%s", out);
  CHECK(strcmp(out, expected) == 0);
  CHECK(seen.channel_count == 0);
}

int main(void) {
  test_a_channel_name_with_a_nul_byte_is_refused_at_init();
  test_base64_round_trips_each_group_length();
  test_unknown_keys_are_skipped();
  test_escaped_strings_decode_and_encode_again();
  test_times_above_2_to_the_53_stay_exact();
  test_malformed_lines_end_the_loop_without_output();
  test_arena_slots_stride_by_the_padded_capacity();
  test_protocol_one_writes_no_slot_index();
  test_protocol_one_uses_only_slot_zero_of_a_multislot_arena();
  test_arena_inputs_that_do_not_hold_their_message_fail();
  test_an_arena_file_shorter_than_its_slots_fails_init();
  test_publish_on_an_input_arena_fails_the_step();
  test_init_failure_keeps_its_class_and_reason();
  test_init_failure_without_a_class_is_a_run_failure();
  if (failures != 0) {
    fprintf(stderr, "%d check(s) failed\n", failures);
    return 1;
  }
  return 0;
}
