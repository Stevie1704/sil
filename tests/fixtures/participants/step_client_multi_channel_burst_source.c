/* Publish left, right, left, right at each Step, with ids 4 * step to
 * 4 * step + 3. The C mirror of
 * tests/participants/multi_channel_burst_source.py. */
#include <sil/step_client.h>

#include "step_client_payload.h"

static int on_step(sil_step_client *client, uint64_t t, uint64_t dt,
                   const sil_step_input *inputs, size_t count, void *user) {
  (void)inputs, (void)count, (void)user;
  static const char *const channels[] = {"left", "right", "left", "right"};
  uint64_t base = t / dt * 4;
  for (int k = 0; k < 4; ++k) {
    unsigned char payload[BIG_PAYLOAD_SIZE];
    big_payload(base + k, payload);
    if (sil_step_publish(client, channels[k], payload, sizeof payload) != 0)
      return 1;
  }
  return 0;
}

int main(void) {
  sil_step_callbacks callbacks = {NULL, on_step, NULL};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
