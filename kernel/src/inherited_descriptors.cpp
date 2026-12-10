#include "inherited_descriptors.hpp"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>

namespace {

constexpr int kFirstInherited = 3;

#if defined(__linux__)
constexpr const char *kDescriptorDirectory = "/proc/self/fd";
#else
constexpr const char *kDescriptorDirectory = "/dev/fd";
#endif

bool mark_close_on_exec(int fd) {
  const int flags = fcntl(fd, F_GETFD);
  if (flags == -1) return errno == EBADF;  // Closed since the listing.
  if (flags & FD_CLOEXEC) return true;
  return fcntl(fd, F_SETFD, flags | FD_CLOEXEC) == 0;
}

// Each descriptor that the directory lists. The directory stream holds a
// descriptor of its own; marking it too is harmless.
bool mark_listed_descriptors() {
  DIR *directory = opendir(kDescriptorDirectory);
  if (directory == nullptr) return false;
  bool marked = true;
  while (marked) {
    errno = 0;
    const dirent *entry = readdir(directory);
    if (entry == nullptr) {
      marked = errno == 0;
      break;
    }
    char *end = nullptr;
    const long fd = strtol(entry->d_name, &end, 10);
    if (end == entry->d_name || *end != '\0' || fd < kFirstInherited) continue;
    marked = mark_close_on_exec(static_cast<int>(fd));
  }
  const int saved = errno;
  closedir(directory);
  errno = saved;
  return marked;
}

}  // namespace

namespace sil {

bool open_closed_standard_descriptors() noexcept {
  for (int fd = 0; fd < kFirstInherited; ++fd) {
    if (fcntl(fd, F_GETFD) != -1 || errno != EBADF) continue;
    // open takes the lowest free number. The lower standard descriptors are
    // open now, so that number is fd.
    if (open("/dev/null", O_RDWR) < 0) return false;
  }
  return true;
}

bool close_inherited_descriptors_on_exec() noexcept {
#if defined(__linux__) && defined(CLOSE_RANGE_CLOEXEC)
  // Linux 5.11 and glibc 2.34. An older kernel fails with ENOSYS or EINVAL.
  if (close_range(kFirstInherited, ~0U, CLOSE_RANGE_CLOEXEC) == 0) return true;
#endif
  return mark_listed_descriptors();
}

}  // namespace sil
