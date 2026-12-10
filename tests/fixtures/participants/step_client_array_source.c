/* Publish one `big.Payload` on `payload` at each Step, with id t / dt.
 * The C mirror of tests/participants/array_source.py. */
#include <sil/step_client.h>

#include "step_client_payload.h"

static int on_step(sil_step_client *client, uint64_t t, uint64_t dt,
                   const sil_step_input *inputs, size_t count, void *user) {
  (void)inputs, (void)count, (void)user;
  unsigned char payload[BIG_PAYLOAD_SIZE];
  big_payload(t / dt, payload);
  return sil_step_publish(client, "payload", payload, sizeof payload);
}

int main(void) {
  sil_step_callbacks callbacks = {NULL, on_step, NULL};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
