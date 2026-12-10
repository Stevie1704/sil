// Native participant that breaks the runner's read end of the one Process
// participant's stdout, so the runner's next read of it fails with EBADF
// (#432). A pipe read end gives no error that a child can cause, so this
// fixture replaces it in the runner's descriptor table instead.
//
// The read end is the only pipe descriptor above stderr that is open for
// reading and blocking: the stdin end is write-only, and the stderr end is
// non-blocking. The task replaces it with a write-only file, which poll
// reports as readable and read rejects.
//
// Its one Task runs once, at 5 ms. A Run with a Process participant of a
// 10 ms Step period therefore fails at the Step at 10 ms.
#include <sil/participant.h>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cstdlib>
#include <string>

namespace {

const sil_api_v1 *g_api = nullptr;

bool is_stdout_read_end(int fd) {
  struct stat st;
  if (fstat(fd, &st) != 0 || !S_ISFIFO(st.st_mode)) return false;
  const int flags = fcntl(fd, F_GETFL);
  return (flags & O_ACCMODE) == O_RDONLY && (flags & O_NONBLOCK) == 0;
}

void break_stdout(void *, uint64_t) {
  int found = -1;
  int count = 0;
  for (int fd = 3; fd < 1024; ++fd) {
    if (!is_stdout_read_end(fd)) continue;
    found = fd;
    ++count;
  }
  if (count != 1) {
    g_api->fail(g_api->ctx, ("found " + std::to_string(count) +
                             " stdout read ends, expected 1")
                                .c_str());
    return;
  }
  const char *tmp = std::getenv("TMPDIR");
  std::string path = std::string(tmp && *tmp ? tmp : "/tmp") +
                     "/sil_stdout_breaker_XXXXXX";
  const int file = mkstemp(path.data());
  if (file < 0) {
    g_api->fail(g_api->ctx, "mkstemp failed");
    return;
  }
  const int write_only = open(path.c_str(), O_WRONLY | O_CLOEXEC);
  unlink(path.c_str());
  close(file);
  if (write_only < 0 || dup2(write_only, found) < 0) {
    g_api->fail(g_api->ctx, "cannot replace the stdout read end");
    return;
  }
  fcntl(found, F_SETFD, FD_CLOEXEC);
  close(write_only);
}

}  // namespace

extern "C" int sil_participant_init(const sil_api_v1 *api, const char *,
                                    const char *) {
  g_api = api;
  return api->register_task(api->ctx, "break_stdout", 1'000'000'000ULL,
                            5'000'000ULL, 0, break_stdout, nullptr);
}
