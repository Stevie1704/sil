/* heartbeat: a C Process participant on the SiL Step client.
 *
 * The kernel starts this program as a child process and steps it over the
 * Step protocol (`sil docs step-protocol`). The Step client
 * (<sil/step_client.h>, libsil_step_client.a) reads and writes the protocol
 * lines; this file has only the behavior. At each Step it publishes one
 * `heartbeat.Beat` Message on the Channel `heartbeat.out`. Replace `on_step`
 * with the behavior of your system under test, or call your vECU from it.
 *
 * Payloads are raw bytes in the Schema's packed little-endian layout.
 * `silschema` generates the struct of each Schema (heartbeat_messages.h,
 * from schemas.json). To read an input, check `inputs[i].size` against the
 * struct size, then copy `inputs[i].data` into the struct with memcpy.
 *
 * The Participant contract applies: no wall-clock reads and no free-running
 * threads. All behavior must come from (t, dt, inputs), or two Runs of the
 * same Manifest give different Recordings and `sil check` fails. Write logs
 * to stderr: stdout carries only protocol lines.
 */
#include <stdio.h>
#include <string.h>

#include <sil/step_client.h>

#include "heartbeat_messages.h"

#define OUT_CHANNEL "heartbeat.out"

/* Refuse a Manifest that does not give this program its output Channel.
 * The kernel reports this as a Manifest error (exit 2). */
static int on_init(sil_step_client *client, const char *name,
                   const sil_step_channel *channels, size_t count,
                   void *user) {
  (void)name, (void)user;
  for (size_t i = 0; i < count; ++i) {
    if (strcmp(channels[i].name, OUT_CHANNEL) == 0 &&
        strcmp(channels[i].schema, "heartbeat.Beat") == 0 &&
        channels[i].direction == SIL_STEP_OUT)
      return 0;
  }
  sil_step_fail(client, SIL_STEP_FAIL_MANIFEST,
                "heartbeat needs the output Channel " OUT_CHANNEL
                " with Schema heartbeat.Beat");
  return 1;
}

/* Advance from t to t + dt (virtual nanoseconds) and publish at t. */
static int on_step(sil_step_client *client, uint64_t t, uint64_t dt,
                   const sil_step_input *inputs, size_t count, void *user) {
  (void)inputs, (void)count, (void)user;
  heartbeat_Beat beat = {.seq = t / dt, .t_ns = t};
  return sil_step_publish(client, OUT_CHANNEL, &beat, sizeof beat);
}

int main(void) {
  sil_step_callbacks callbacks = {on_init, on_step, NULL};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
