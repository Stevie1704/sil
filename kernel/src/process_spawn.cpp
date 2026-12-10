#include "process_spawn.hpp"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <unistd.h>

#include <algorithm>
#include <cstddef>
#include <string_view>

#if defined(__APPLE__)
#include <crt_externs.h>
#endif

namespace sil {

namespace {

// Where libc keeps the environment that execvp passes on. The child replaces
// it with the prepared one. The parent reads the slot's address before fork,
// so the child does not call _NSGetEnviron.
char ***environment_slot() {
#if defined(__APPLE__)
  return _NSGetEnviron();
#else
  return &environ;
#endif
}

// Closes its descriptor when it goes out of scope, unless it was released.
class OwnedDescriptor {
 public:
  OwnedDescriptor() = default;
  OwnedDescriptor(const OwnedDescriptor &) = delete;
  OwnedDescriptor &operator=(const OwnedDescriptor &) = delete;
  ~OwnedDescriptor() { reset(); }

  int get() const { return fd_; }
  void reset(int fd = -1) {
    if (fd_ >= 0) close(fd_);
    fd_ = fd;
  }
  int release() {
    const int fd = fd_;
    fd_ = -1;
    return fd;
  }

 private:
  int fd_ = -1;
};

struct Pipe {
  OwnedDescriptor read;
  OwnedDescriptor write;
};

// Opens a pipe whose two ends close on exec, so no sibling child gets them.
// On failure, errno is the failing call's.
bool open_pipe(Pipe &pipe_ends) {
  int fds[2];
#ifdef __linux__
  if (pipe2(fds, O_CLOEXEC) != 0) return false;
  pipe_ends.read.reset(fds[0]);
  pipe_ends.write.reset(fds[1]);
  return true;
#else
  // macOS has no pipe2. Kernel code forks only from this thread, so a fork
  // between pipe and fcntl can come only from a thread of a Native
  // participant.
  if (pipe(fds) != 0) return false;
  pipe_ends.read.reset(fds[0]);
  pipe_ends.write.reset(fds[1]);
  return fcntl(fds[0], F_SETFD, FD_CLOEXEC) == 0 &&
         fcntl(fds[1], F_SETFD, FD_CLOEXEC) == 0;
#endif
}

std::vector<char *> null_terminated(const std::vector<std::string> &items) {
  std::vector<char *> pointers;
  pointers.reserve(items.size() + 1);
  for (const std::string &item : items)
    pointers.push_back(const_cast<char *>(item.c_str()));
  pointers.push_back(nullptr);
  return pointers;
}

std::string_view variable_name(std::string_view entry) {
  return entry.substr(0, entry.find('='));
}

// --- child path: from fork to exec ------------------------------------------
//
// A Native participant thread can hold a libc lock (malloc, the environment)
// at fork, so the child calls only async-signal-safe functions: setpgid,
// write, dup2, fcntl, chdir, sigemptyset, sigaction, execvp and _exit. It
// allocates nothing and reads only what the parent prepared in ChildPlan.
// tests/test_process_spawn_child_path.py checks the calls in this section.
//
// execvp with a replaced environment does not allocate: glibc (2.24 and
// later, posix/execvpe.c) and Apple Libc (gen/FreeBSD/exec.c) build the PATH
// candidate and the ENOEXEC `/bin/sh` argv on the stack, and both read PATH
// from the environment that the child set.

struct ChildPlan {
  char *const *argv;
  char **envp;
  char ***environment_slot;
  const char *working_directory;
  int stdio_sources[3];  // the pipe ends for descriptors 0, 1 and 2
  int group_ready;       // the write end of the #289 handshake
};

// Writes "<prefix><errno>\n" to stderr and exits 127. strerror and perror are
// not async-signal-safe, so the errno is written as a number.
template <size_t N>
[[noreturn]] void exit_child(const char (&prefix)[N]) {
  unsigned value = unsigned(errno);
  char text[N + 12];
  size_t length = N - 1;
  for (size_t i = 0; i < length; ++i) text[i] = prefix[i];
  char digits[10];
  size_t count = 0;
  do {
    digits[count++] = char('0' + value % 10);
    value /= 10;
  } while (value != 0);
  while (count > 0) text[length++] = digits[--count];
  text[length++] = '\n';
  (void)!write(STDERR_FILENO, text, length);
  _exit(127);
}

// Puts the three pipe ends on descriptors 0, 1 and 2. When the runner started
// with stdio closed, a pipe end can already have one of these numbers.
void move_stdio(const int (&sources)[3]) {
  int moved[3] = {sources[0], sources[1], sources[2]};
  // A source on another target's number would be overwritten by the dup2 of
  // that target, so lift it above stderr first. The copy closes on exec.
  for (int target = 0; target < 3; ++target) {
    if (moved[target] >= 3 || moved[target] == target) continue;
    moved[target] = fcntl(moved[target], F_DUPFD_CLOEXEC, 3);
    if (moved[target] < 0) exit_child("sil: stdio participant: errno ");
  }
  for (int target = 0; target < 3; ++target) {
    // dup2 onto the same number does nothing and keeps close-on-exec, so
    // clear the flag instead.
    if (moved[target] == target) {
      if (fcntl(target, F_SETFD, 0) != 0)
        exit_child("sil: stdio participant: errno ");
    } else if (dup2(moved[target], target) < 0) {
      exit_child("sil: stdio participant: errno ");
    }
  }
  // Every source end closes on exec, so the child keeps none of them.
}

[[noreturn]] void run_child(const ChildPlan &plan) {
  // Keep every descendant in a group owned by this Process participant. Set
  // the group before all other pre-exec work, then tell the parent (#289).
  if (setpgid(0, 0) != 0) exit_child("sil: setpgid participant: errno ");
  (void)!write(plan.group_ready, "", 1);
  move_stdio(plan.stdio_sources);
  if (chdir(plan.working_directory) != 0)
    exit_child("sil: chdir participant: errno ");
  // The runner ignores SIGPIPE, and an ignored disposition survives exec.
  // Other dispositions stay as they are: a caught signal resets on exec.
  struct sigaction default_action = {};
  default_action.sa_handler = SIG_DFL;
  sigemptyset(&default_action.sa_mask);
  if (sigaction(SIGPIPE, &default_action, nullptr) != 0)
    exit_child("sil: sigaction participant: errno ");
  *plan.environment_slot = plan.envp;
  execvp(plan.argv[0], plan.argv);
  exit_child("sil: exec participant: errno ");
}

// --- end of the child path ---------------------------------------------------

SpawnedChild spawn_failure(const char *call, int error) {
  SpawnedChild failed;
  failed.failed_call = call;
  failed.error = error;
  return failed;
}

// Waits until the child has its group, so nothing can signal the group before
// it exists. Only the child calls setpgid: if the parent also calls it, the
// two calls can race on macOS, and both can fail with EPERM (#289). EOF
// instead of the byte means the child exited first. That needs no action
// here: the next exchange finds the dead child.
void wait_for_group(int group_ready) {
  for (;;) {
    char byte;
    if (read(group_ready, &byte, 1) < 0 && errno == EINTR) continue;
    return;
  }
}

}  // namespace

std::vector<std::string> environment_with(
    const std::vector<std::string> &overrides) {
  std::vector<std::string> environment;
  for (char **entry = *environment_slot(); entry && *entry; ++entry) {
    const std::string_view inherited(*entry);
    const bool overridden = std::any_of(
        overrides.begin(), overrides.end(), [&](const std::string &item) {
          return variable_name(item) == variable_name(inherited);
        });
    if (!overridden) environment.emplace_back(inherited);
  }
  environment.insert(environment.end(), overrides.begin(), overrides.end());
  return environment;
}

SpawnedChild spawn_child(const ChildLaunch &launch) {
  const std::vector<char *> argv = null_terminated(launch.argv);
  std::vector<char *> envp = null_terminated(launch.environment);

  // A failed pipe or fork returns at once; each Pipe closes its own ends.
  Pipe to_child, from_child, child_errors, group_ready;
  for (Pipe *pipe_ends : {&to_child, &from_child, &child_errors, &group_ready})
    if (!open_pipe(*pipe_ends)) return spawn_failure("pipe", errno);

  const ChildPlan plan{argv.data(),
                       envp.data(),
                       environment_slot(),
                       launch.working_directory.c_str(),
                       {to_child.read.get(), from_child.write.get(),
                        child_errors.write.get()},
                       group_ready.write.get()};
  const pid_t pid = fork();
  if (pid < 0) return spawn_failure("fork", errno);
  if (pid == 0) run_child(plan);

  group_ready.write.reset();
  wait_for_group(group_ready.read.get());
  SpawnedChild child;
  child.pid = pid;
  child.stdin_fd = to_child.write.release();
  child.stdout_fd = from_child.read.release();
  child.stderr_fd = child_errors.read.release();
  return child;  // The child's ends close with their Pipe.
}

}  // namespace sil
