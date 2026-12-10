/* Fail before `ready`, in the class that argv[1] names. The C mirror of
 * tests/participants/reject_at_init.py:
 *
 *   RejectAtInit  the init line cannot be honoured: a Manifest error.
 *   FailAtInit    the participant's own initialization failed: a Run failure.
 */
#include <sil/step_client.h>

#include <string.h>

static int on_init(sil_step_client *client, const char *name,
                   const sil_step_channel *channels, size_t count,
                   void *user) {
  (void)name, (void)channels, (void)count;
  if (strcmp(user, "RejectAtInit") == 0) {
    sil_step_fail(client, SIL_STEP_FAIL_MANIFEST,
                  "this participant refuses its init line");
  } else {
    sil_step_fail(client, SIL_STEP_FAIL_RUN,
                  "the participant's own initialization failed");
  }
  return 1;
}

int main(int argc, char **argv) {
  if (argc != 2) {
    fprintf(stderr, "usage: %s RejectAtInit|FailAtInit\n", argv[0]);
    return 2;
  }
  sil_step_callbacks callbacks = {on_init, NULL, argv[1]};
  return sil_step_run(stdin, stdout, &callbacks) == 0 ? 0 : 1;
}
