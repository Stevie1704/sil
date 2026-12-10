/* Publish two `big.Payload` Messages on `payload` at each Step, with ids
 * 2 * step and 2 * step + 1. The C mirror of
 * tests/participants/burst_array_source.py. */
#include <sil/step_client.h>

#include "step_client_payload.h"

static int on_step(sil_step_client *client, uint64_t t, uint64_t dt,
                   const sil_step_input *inputs, size_t count, void *user) {
  (void)inputs, (void)count, (void)user;
  uint64_t step = t / dt;
  for (uint64_t id = step * 2; id < step * 2 + 2; ++id) {
    unsigned char payload[BIG_PAYLOAD_SIZE];
    big_payload(id, payload);
    if (sil_step_publish(client, "payload", payload, sizeof payload) != 0)
      return 1;
  }
  return 0;
}

int main(void) {
  sil_step_callbacks callbacks = {NULL, on_step, NULL};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
