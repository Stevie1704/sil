#pragma once

#include <sys/types.h>

#include <string>
#include <vector>

namespace sil {

// Everything a Process participant's child needs, prepared in the parent.
// Between fork and exec the child only reads it (issue #430).
struct ChildLaunch {
  // argv[0] is the program. A bare name is looked up in the PATH of
  // `environment`, as execvp does.
  std::vector<std::string> argv;
  // The complete environment of the child, as "NAME=value" entries.
  std::vector<std::string> environment;
  std::string working_directory;
};

// This process's environment as "NAME=value" entries. Each "NAME=value" of
// `overrides` replaces the inherited entry of that name, or is added.
std::vector<std::string> environment_with(
    const std::vector<std::string> &overrides);

// The parent's view of a started child, or why it did not start.
struct SpawnedChild {
  pid_t pid = -1;  // -1 when the spawn failed
  // The parent ends of the child's stdin, stdout and stderr pipes. They close
  // on exec.
  int stdin_fd = -1;
  int stdout_fd = -1;
  int stderr_fd = -1;
  // On failure: the system call that failed ("pipe" or "fork") and its errno.
  // Every descriptor that the spawn opened is closed again.
  const char *failed_call = nullptr;
  int error = 0;
};

// Starts `launch` in its own process group, whose ID is the child's PID.
// Returns after the child has set its group (#289), so the parent can signal
// the group at once. The child gets the three pipes as stdin, stdout and
// stderr and no other descriptor, and starts with the default SIGPIPE
// disposition. A child that cannot set its group, its descriptors or its
// directory, or cannot exec, writes the failing call and its errno to its
// stderr and exits 127.
SpawnedChild spawn_child(const ChildLaunch &launch);

}  // namespace sil
