#pragma once

#include <sys/types.h>

#include <functional>
#include <string>
#include <vector>

namespace sil {

// Everything a Process participant's child needs, prepared in the parent.
// Between fork and exec the child only reads it (issue #430).
struct ChildLaunch {
  // argv[0] is the program. A bare name is looked up in the PATH of
  // `environment` with the rules of execvp; the parent does the search.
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
  // On failure: the system call that failed and its errno. The parent's
  // calls are "pipe", "fcntl" (macOS), "fork" and "poll"; the child's are
  // "setpgid", "fcntl", "dup2", "chdir", "sigaction" and "exec". Every
  // descriptor that the spawn opened is closed again, and a child that
  // started is reaped.
  const char *failed_call = nullptr;
  int error = 0;
  // True when `stop_waiting` ended the wait for exec. The child was killed
  // and reaped.
  bool stopped = false;
};

// Starts `launch` in its own process group, whose ID is the child's PID.
// Returns after the child has called exec, so the group exists (#289) and the
// parent can signal it at once. The child gets the three pipes as stdin,
// stdout and stderr and no other descriptor, and starts with the default
// SIGPIPE disposition. When the child cannot set its group, its descriptors
// or its directory, or cannot exec, the spawn fails with that call.
//
// While it waits for exec, the spawn calls `stop_waiting` about every 10 ms.
// When it returns true, the spawn kills and reaps the child and returns
// `stopped`. Without it, the wait has no limit.
SpawnedChild spawn_child(const ChildLaunch &launch,
                         const std::function<bool()> &stop_waiting = {});

}  // namespace sil
