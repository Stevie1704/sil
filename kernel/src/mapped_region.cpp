#include "mapped_region.hpp"

#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <utility>
#include <vector>

namespace sil {

namespace {

std::string failed(const char *call, const std::string &path, int error) {
  return std::string(call) + " failed for '" + path + "': " +
         std::strerror(error);
}

// Gives the file `size` bytes with their blocks reserved, so that a write
// through the mapping cannot find the file system full. A sparse file gets its
// blocks only at the first write, and on Linux a full file system then gives
// SIGBUS. Answers 0 or the error, and sets `call` to the call that failed.
int reserve(int fd, size_t size, const char *&call) {
#if defined(__APPLE__)
  // On a full APFS volume a sparse mapping gave no SIGBUS and no msync error
  // (#432): the Run passed, and the bytes past the free space were only in
  // memory. F_PREALLOCATE gives ENOSPC instead, before the Run starts. macOS
  // has no posix_fallocate. F_PREALLOCATE reserves the blocks past the end of
  // the file; ftruncate then makes them part of the file. A file system
  // without F_PREALLOCATE gets the blocks by writes of zeros instead.
  call = "fcntl(F_PREALLOCATE)";
  fstore_t store{F_ALLOCATEALL, F_PEOFPOSMODE, 0, off_t(size), 0};
  if (size > 0 && fcntl(fd, F_PREALLOCATE, &store) == -1) {
    if (errno != ENOTSUP) return errno;
    call = "pwrite";
    if (const int error = reserve_by_writing_zeros(fd, size)) return error;
  }
  call = "ftruncate";
  return ftruncate(fd, off_t(size)) == 0 ? 0 : errno;
#else
  // posix_fallocate also sets the size. It answers the error code and does not
  // set errno.
  call = "posix_fallocate";
  return size > 0 ? posix_fallocate(fd, 0, off_t(size)) : 0;
#endif
}

}  // namespace

int reserve_by_writing_zeros(int fd, size_t size) {
  static const char kZeros[64 * 1024] = {};
  size_t written = 0;
  while (written < size) {
    const size_t chunk = std::min(sizeof kZeros, size - written);
    const ssize_t n = pwrite(fd, kZeros, chunk, off_t(written));
    if (n < 0 && errno == EINTR) continue;
    if (n < 0) return errno;
    written += size_t(n);
  }
  return 0;
}

MappedRegion::~MappedRegion() { release(); }

MappedRegion::MappedRegion(MappedRegion &&other) noexcept
    : fd_(other.fd_), path_(std::move(other.path_)), base_(other.base_),
      size_(other.size_) {
  other.fd_ = -1;
  other.path_.clear();  // a moved-from std::string is only valid, not empty
  other.base_ = nullptr;
  other.size_ = 0;
}

MappedRegion &MappedRegion::operator=(MappedRegion &&other) noexcept {
  if (this != &other) {
    release();
    fd_ = std::exchange(other.fd_, -1);
    path_ = std::move(other.path_);
    other.path_.clear();
    base_ = std::exchange(other.base_, nullptr);
    size_ = std::exchange(other.size_, size_t(0));
  }
  return *this;
}

MappedRegion MappedRegion::create(const std::string &prefix, size_t size,
                                  std::string &error) {
  // A plain temp file (not POSIX shm) for portability: the child maps it by
  // path, so it must be nameable on the filesystem. Created in the OS temp dir.
  const char *tmp = getenv("TMPDIR");
  const std::string tpl =
      (tmp && *tmp ? std::string(tmp) : std::string("/tmp")) + "/" + prefix +
      "XXXXXX";
  std::vector<char> path(tpl.begin(), tpl.end());
  path.push_back('\0');

  MappedRegion region;
  // Close on exec: a child maps the region by its path, not by this
  // descriptor.
  region.fd_ = mkostemp(path.data(), O_CLOEXEC);
  if (region.fd_ < 0) {
    error = failed("mkostemp", tpl, errno);
    return region;
  }
  region.path_ = path.data();
  const char *call = nullptr;
  if (const int reserve_error = reserve(region.fd_, size, call)) {
    error = failed(call, region.path_, reserve_error);
    region.release();
    return region;
  }
  void *base =
      mmap(nullptr, size, PROT_READ | PROT_WRITE, MAP_SHARED, region.fd_, 0);
  if (base == MAP_FAILED) {
    error = failed("mmap", region.path_, errno);
    region.release();
    return region;
  }
  region.base_ = base;
  region.size_ = size;
  return region;
}

void MappedRegion::release() noexcept {
  if (base_) {
    munmap(base_, size_);
    base_ = nullptr;
  }
  size_ = 0;
  if (fd_ >= 0) {
    close(fd_);
    fd_ = -1;
  }
  if (!path_.empty()) {
    unlink(path_.c_str());
    path_.clear();
  }
}

}  // namespace sil
