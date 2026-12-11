/* Step client: the child side of the Step protocol for C and C++ Process
 * participants (docs/step-protocol.md).
 *
 * The client reads the kernel's JSON lines, decodes the inline base64
 * payloads, calls the participant's callbacks and writes the response lines.
 * Payloads are raw bytes: overlay the struct that `silschema` generates for
 * the Channel's Schema. The client does not decode Schema fields.
 *
 * The client also carries Channels with `transport: "shm"`. It maps each
 * Arena at `init` and strides the slots by `16 + shm_capacity`. It answers
 * `ready` with protocol 2 when the `init` offers 2, else with protocol 1.
 * The participant does not see the transport. An Arena input has the same
 * `data` and `size` as an inline one. `sil_step_publish` fills the Arena
 * slots first (only slot 0 under protocol 1), then falls back to inline. A
 * stale or over-capacity Arena input answers the Step with `fail` (a Run
 * failure).
 *
 * The client gives Channel names as C strings. Thus it answers an `init`
 * line with a NUL byte in a Channel name with `fail` (a Manifest error).
 *
 * Link the static library `sil_step_client`. The client writes only protocol
 * lines to its output stream. Write logs and debug output to stderr.
 */
#ifndef SIL_STEP_CLIENT_H
#define SIL_STEP_CLIENT_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum sil_step_direction {
  SIL_STEP_IN,
  SIL_STEP_OUT
} sil_step_direction;

/* One Channel of the `init` line, in the order of the line. */
typedef struct sil_step_channel {
  const char *name;
  const char *schema;
  sil_step_direction direction;
} sil_step_channel;

/* One input Message of a Step, in received (global Publish) order. */
typedef struct sil_step_input {
  const char *channel;
  uint64_t publish_ns;
  const uint8_t *data;
  size_t size;
} sil_step_input;

/* The class of a failure that `sil_step_fail` reports. */
typedef enum sil_step_failure {
  /* At `init`: the participant cannot honour its init line. The kernel
   * reports a Manifest error (exit 2). */
  SIL_STEP_FAIL_MANIFEST,
  /* The participant accepted the contract, but its own work failed. The
   * kernel reports a Run failure (exit 1). This is the class of an `init`
   * failure that does not call `sil_step_fail`. */
  SIL_STEP_FAIL_RUN
} sil_step_failure;

/* The state of one protocol loop. The callbacks get it to publish outputs
 * and to report a failure. */
typedef struct sil_step_client sil_step_client;

/* Callbacks return 0 on success. A non-zero return answers the request with a
 * `fail` line; its reason is the one given to `sil_step_fail`, if any.
 * All pointers that a callback gets are valid only during that call. */
typedef struct sil_step_callbacks {
  /* Optional. Called once, after the client accepted the init line. */
  int (*on_init)(sil_step_client *client, const char *name,
                 const sil_step_channel *channels, size_t channel_count,
                 void *user);
  /* Optional. Advance from t to t + dt (virtual nanoseconds). Publish the
   * outputs of this Step with `sil_step_publish`. */
  int (*on_step)(sil_step_client *client, uint64_t t, uint64_t dt,
                 const sil_step_input *inputs, size_t input_count,
                 void *user);
  void *user;
} sil_step_callbacks;

/* Run the protocol loop on `in` and `out`, normally stdin and stdout.
 * Returns 0 after `shutdown`, or after a `fail` answer to `init`. Returns
 * non-zero on a protocol error (a malformed line, an unexpected request, or
 * end of input before `shutdown`), with a diagnostic on stderr. */
int sil_step_run(FILE *in, FILE *out, const sil_step_callbacks *callbacks);

/* Append one output Message of the current Step. The client copies the bytes
 * and keeps the order of the calls. Returns 0, or -1 when no Step is active
 * or memory is not available. Also returns -1, with the reason set, when the
 * Channel is an Arena-backed input or the payload is larger than its slot. */
int sil_step_publish(sil_step_client *client, const char *channel,
                     const void *data, size_t size);

/* Give the reason (and, at `init`, the class) of the failure that the
 * callback reports with its non-zero return. A Step failure is always a Run
 * failure. The client copies `reason`. */
void sil_step_fail(sil_step_client *client, sil_step_failure failure,
                   const char *reason);

#ifdef __cplusplus
}
#endif

#endif /* SIL_STEP_CLIENT_H */
