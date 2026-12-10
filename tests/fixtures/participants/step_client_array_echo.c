/* Publish each input payload again, unchanged, on `mirror`. The C mirror of
 * tests/participants/array_echo.py: the `mirror` Recording proves that the
 * input bytes arrived unchanged. */
#include <sil/step_client.h>

static int on_step(sil_step_client *client, uint64_t t, uint64_t dt,
                   const sil_step_input *inputs, size_t count, void *user) {
  (void)t, (void)dt, (void)user;
  for (size_t i = 0; i < count; ++i) {
    if (sil_step_publish(client, "mirror", inputs[i].data, inputs[i].size) != 0)
      return 1;
  }
  return 0;
}

int main(void) {
  sil_step_callbacks callbacks = {NULL, on_step, NULL};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
