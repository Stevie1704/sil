#include "mapped_region.hpp"

#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <string>
#include <utility>

namespace {

using sil::MappedRegion;

/** Fail the test process with a useful message when an invariant is false. */
void check(bool condition, const std::string &message) {
  if (!condition) throw std::runtime_error(message);
}

bool exists(const std::string &path) {
  struct stat st;
  return !path.empty() && stat(path.c_str(), &st) == 0;
}

/** Create a region and fail the test if the environment cannot supply one. */
MappedRegion make(size_t size) {
  std::string error;
  MappedRegion region = MappedRegion::create("sil_region_test_", size, error);
  check(bool(region), "could not create a region: " + error);
  check(error.empty(), "a successful create reported '" + error + "'");
  return region;
}

void test_region_is_mapped_and_named_while_it_lives() {
  MappedRegion region = make(64);
  check(exists(region.path()), "region file is missing while the region lives");
  check(region.path().find("sil_region_test_") != std::string::npos,
        "region file does not carry the requested prefix");
  // Writing through the mapping must reach the file the child would open.
  std::memset(region.base(), 0xAB, 64);
  check(static_cast<uint8_t *>(region.base())[63] == 0xAB,
        "mapping is not writable");
}

void test_destruction_unlinks_the_file() {
  std::string path;
  {
    MappedRegion region = make(64);
    path = region.path();
  }
  check(!exists(path), "region file survived the region: " + path);
}

void test_move_transfers_ownership_exactly_once() {
  MappedRegion source = make(64);
  const std::string path = source.path();

  MappedRegion moved = std::move(source);
  check(!source, "moved-from region still claims a mapping");
  check(source.path().empty(), "moved-from region still claims a path");
  check(exists(path), "moving a region unlinked its file");
  check(moved.path() == path, "moved region lost its path");

  {
    MappedRegion sink = make(64);
    const std::string replaced = sink.path();
    sink = std::move(moved);
    check(!exists(replaced),
          "move-assignment leaked the region it replaced: " + replaced);
    check(sink.path() == path, "move-assignment lost the source path");
  }
  check(!exists(path), "region file survived the last owner: " + path);
}

bool contains(const std::string &text, const std::string &part) {
  return text.find(part) != std::string::npos;
}

// Points TMPDIR to `directory` while it is in scope.
class TempDirectory {
 public:
  explicit TempDirectory(const std::string &directory) {
    const char *saved = getenv("TMPDIR");
    had_ = saved != nullptr;
    if (had_) previous_ = saved;
    setenv("TMPDIR", directory.c_str(), 1);
  }
  ~TempDirectory() {
    if (had_) setenv("TMPDIR", previous_.c_str(), 1);
    else unsetenv("TMPDIR");
  }

 private:
  bool had_ = false;
  std::string previous_;
};

// Limits the size of a new file while it is in scope.
class FileSizeLimit {
 public:
  explicit FileSizeLimit(rlim_t bytes) {
    getrlimit(RLIMIT_FSIZE, &saved_);
    rlimit limited = saved_;
    limited.rlim_cur = bytes;
    setrlimit(RLIMIT_FSIZE, &limited);
  }
  ~FileSizeLimit() { setrlimit(RLIMIT_FSIZE, &saved_); }

 private:
  rlimit saved_{};
};

MappedRegion create_failing(size_t size, std::string &error) {
  MappedRegion region = MappedRegion::create("sil_region_test_", size, error);
  check(!region, "create succeeded where it must fail");
  check(region.path().empty(), "a failed create still claims a path");
  return region;
}

void test_a_missing_temp_directory_names_the_system_error() {
  TempDirectory tmp("/sil-no-such-directory");
  std::string error;
  create_failing(64, error);
  check(contains(error, "mkostemp failed"), "no failed call: " + error);
  check(contains(error, "/sil-no-such-directory/sil_region_test_"),
        "the error does not name the file: " + error);
  check(contains(error, std::strerror(ENOENT)),
        "the error does not name ENOENT: " + error);
}

void test_a_read_only_temp_directory_names_the_system_error() {
  if (geteuid() == 0) return;  // root writes to a read-only directory
  char tpl[] = "/tmp/sil_region_ro_XXXXXX";
  check(mkdtemp(tpl) != nullptr, "could not make a directory");
  const std::string directory = tpl;
  chmod(directory.c_str(), 0500);
  std::string error;
  {
    TempDirectory tmp(directory);
    MappedRegion region =
        MappedRegion::create("sil_region_test_", 64, error);
    check(!region, "create succeeded in a read-only directory");
  }
  rmdir(directory.c_str());
  check(contains(error, std::strerror(EACCES)),
        "the error does not name EACCES: " + error);
}

void test_an_unreservable_size_names_the_system_error() {
  // The blocks are reserved at create, so a size that the file system does not
  // give is an error here, not a SIGBUS at the first write through the mapping.
  std::string error;
  {
    FileSizeLimit limit(4096);
    create_failing(1 << 20, error);
  }
  check(contains(error, std::strerror(EFBIG)),
        "the error does not name EFBIG: " + error);
  check(contains(error, "sil_region_test_"),
        "the error does not name the file: " + error);
}

// The macOS fallback for a file system without F_PREALLOCATE. No local file
// system gives ENOTSUP there, so the test calls the fallback directly.
int temporary_file(std::string &path) {
  char tpl[] = "/tmp/sil_region_zeros_XXXXXX";
  const int fd = mkstemp(tpl);
  check(fd >= 0, "could not make a file");
  path = tpl;
  return fd;
}

void test_writing_zeros_reserves_every_block() {
  std::string path;
  const int fd = temporary_file(path);
  const size_t size = (1 << 20) + 100;
  const int error = sil::reserve_by_writing_zeros(fd, size);
  struct stat st {};
  fstat(fd, &st);
  close(fd);
  unlink(path.c_str());
  check(error == 0, std::string("writing zeros failed: ") +
                        std::strerror(error));
  check(st.st_size == off_t(size), "the file does not have the size");
  check(off_t(st.st_blocks) * 512 >= off_t(size),
        "the file is sparse after writing zeros");
}

void test_writing_zeros_answers_the_system_error() {
  std::string path;
  const int fd = temporary_file(path);
  int error = 0;
  {
    FileSizeLimit limit(4096);
    error = sil::reserve_by_writing_zeros(fd, 1 << 20);
  }
  close(fd);
  unlink(path.c_str());
  check(error == EFBIG, std::string("expected EFBIG, got ") +
                            std::strerror(error));
}

void test_an_unmappable_size_reports_a_reason() {
  std::string error;
  create_failing(SIZE_MAX / 2, error);
  check(!error.empty(), "an unmappable size reported no reason");
}

}  // namespace

int main() {
  std::signal(SIGXFSZ, SIG_IGN);
  try {
    test_region_is_mapped_and_named_while_it_lives();
    test_destruction_unlinks_the_file();
    test_move_transfers_ownership_exactly_once();
    test_a_missing_temp_directory_names_the_system_error();
    test_a_read_only_temp_directory_names_the_system_error();
    test_an_unreservable_size_names_the_system_error();
    test_an_unmappable_size_reports_a_reason();
    test_writing_zeros_reserves_every_block();
    test_writing_zeros_answers_the_system_error();
  } catch (const std::exception &e) {
    std::cerr << "mapped region test failed: " << e.what() << '\n';
    return 1;
  }
  return 0;
}
