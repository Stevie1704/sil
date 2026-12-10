#pragma once

#include <cstddef>
#include <string>

namespace sil {

// A memory-mapped temp file that owns its whole lifetime: the mapping, the file
// descriptor, and the directory entry. Destruction releases all three, so a
// scope that throws before the region reaches its owner needs no hand-written
// rollback — in particular a constructor that maps several regions and then
// fails releases the earlier ones through their own destructors.
//
// The file stays on the filesystem for as long as the region lives, because a
// forked child maps the same file by path at load. The unlink happens at
// destruction, never earlier.
//
// The region does not choose an error taxonomy: `create` reports failure
// through `error` and returns an empty region, and the call site raises the
// exception class that call site already uses.
//
// Move-only: exactly one owner unlinks the file.
class MappedRegion {
 public:
  MappedRegion() = default;
  ~MappedRegion();

  MappedRegion(MappedRegion &&other) noexcept;
  MappedRegion &operator=(MappedRegion &&other) noexcept;
  MappedRegion(const MappedRegion &) = delete;
  MappedRegion &operator=(const MappedRegion &) = delete;

  // Creates "<TMPDIR or /tmp>/<prefix>XXXXXX", sizes it to `size` bytes with
  // its blocks reserved (posix_fallocate on Linux, F_PREALLOCATE and ftruncate
  // on macOS, or writes of zeros where F_PREALLOCATE is not supported), and
  // maps it MAP_SHARED read/write. The contents are zero. On
  // failure returns an empty region, leaves no file behind, and sets `error`
  // to "<call> failed for '<file>': <system error>", for example
  // "posix_fallocate failed for '/tmp/sil_arena_Ab12Cd': No space left on
  // device". `error` is left untouched on success, so test it through the
  // returned region rather than through the string.
  static MappedRegion create(const std::string &prefix, size_t size,
                             std::string &error);

  explicit operator bool() const { return base_ != nullptr; }
  // Start of the mapping; null for an empty region.
  void *base() const { return base_; }
  // The file name a child maps to reach the same region; empty when unmapped.
  const std::string &path() const { return path_; }

 private:
  void release() noexcept;

  int fd_ = -1;
  std::string path_;
  void *base_ = nullptr;
  size_t size_ = 0;
};

// Gives the file `size` bytes with their blocks reserved by writes of zeros.
// Answers 0 or the errno of the failed write. MappedRegion::create uses it on
// a macOS file system without F_PREALLOCATE; it is public for its test.
int reserve_by_writing_zeros(int fd, size_t size);

}  // namespace sil
