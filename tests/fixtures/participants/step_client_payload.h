/* The `big.Payload` Message of the Step client fixtures, as the Python
 * fixtures in tests/participants/ build it: id (u64), blob (4 x u8) and
 * samples (8 x f32), packed, 44 bytes. The fields are copied in host byte
 * order, so the bytes match the little-endian Schema only on a
 * little-endian host. */
#ifndef STEP_CLIENT_PAYLOAD_H
#define STEP_CLIENT_PAYLOAD_H

#include <stdint.h>
#include <string.h>

#define BIG_PAYLOAD_SIZE 44

static void big_payload(uint64_t id, unsigned char out[BIG_PAYLOAD_SIZE]) {
  memcpy(out, &id, 8);
  for (int k = 0; k < 4; ++k) out[8 + k] = (unsigned char)((id + k) % 256);
  for (int k = 0; k < 8; ++k) {
    float sample = (float)(id * 10 + k);
    memcpy(out + 12 + 4 * k, &sample, 4);
  }
}

#endif
