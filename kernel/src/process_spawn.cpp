#include "process_spawn.hpp"

#include <errno.h>
#include <fcntl.h>
#include <paths.h>
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cstddef>
#include <iterator>
#include <string_view>

#if defined(__APPLE__)
#include <crt_externs.h>
#endif

namespace sil {

namespace {

// Where libc keeps this process's environment.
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
// Returns the call that failed, with its errno in errno, or nullptr.
const char *open_pipe(Pipe &pipe_ends) {
  int fds[2];
#ifdef __linux__
  if (pipe2(fds, O_CLOEXEC) != 0) return "pipe";
  pipe_ends.read.reset(fds[0]);
  pipe_ends.write.reset(fds[1]);
  return nullptr;
#else
  // macOS has no pipe2. Kernel code forks only from this thread, so a fork
  // between pipe and fcntl can come only from a thread of a Native
  // participant.
  if (pipe(fds) != 0) return "pipe";
  pipe_ends.read.reset(fds[0]);
  pipe_ends.write.reset(fds[1]);
  if (fcntl(fds[0], F_SETFD, FD_CLOEXEC) != 0 ||
      fcntl(fds[1], F_SETFD, FD_CLOEXEC) != 0)
    return "fcntl";
  return nullptr;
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

// The PATH of the prepared environment, or the libc default when it has none,
// as execvp reads it.
std::string_view search_path(const std::vector<std::string> &environment) {
  for (const std::string &entry : environment)
    if (variable_name(entry) == "PATH")
      return std::string_view(entry).substr(sizeof "PATH");
  return _PATH_DEFPATH;
}

// The files that execvp would try for `program`, in its order: a name with a
// '/' as it is; else the name in each PATH entry, where an empty entry is the
// working directory.
std::vector<std::string> exec_candidates(
    const std::string &program, const std::vector<std::string> &environment) {
  if (program.empty()) return {};
  if (program.find('/') != std::string::npos) return {program};
  std::vector<std::string> candidates;
  std::string_view path = search_path(environment);
  for (;;) {
    const size_t colon = path.find(':');
    const std::string_view directory = path.substr(0, colon);
    candidates.push_back(directory.empty()
                             ? program
                             : std::string(directory) + "/" + program);
    if (colon == std::string_view::npos) break;
    path.remove_prefix(colon + 1);
  }
  return candidates;
}

constexpr const char *kShell = "/bin/sh";

// For a candidate that exec rejects with ENOEXEC, execvp runs it under
// /bin/sh: `/bin/sh <candidate> <argv[1]...>`.
std::vector<std::vector<char *>> shell_argvs(
    const std::vector<std::string> &candidates,
    const std::vector<std::string> &argv) {
  std::vector<std::vector<char *>> shells;
  shells.reserve(candidates.size());
  for (const std::string &candidate : candidates) {
    std::vector<char *> shell{const_cast<char *>(kShell),
                              const_cast<char *>(candidate.c_str())};
    for (size_t i = 1; i < argv.size(); ++i)
      shell.push_back(const_cast<char *>(argv[i].c_str()));
    shell.push_back(nullptr);
    shells.push_back(std::move(shell));
  }
  return shells;
}

// The calls that the child can fail in. The child reports the index and the
// errno; the parent turns them into the call name and the strerror text.
enum class ChildCall : int { Setpgid, Fcntl, Dup2, Chdir, Sigaction, Exec };

constexpr const char *kChildCallNames[] = {"setpgid", "fcntl",     "dup2",
                                           "chdir",   "sigaction", "exec"};

struct ChildFailure {
  ChildCall call;
  int error;
};

// --- child path: from fork to exec ------------------------------------------
//
// A Native participant thread can hold a libc lock (malloc, the environment)
// at fork, so the child calls only async-signal-safe functions: setpgid,
// write, dup2, fcntl, chdir, sigemptyset, sigaction, execve and _exit. It
// allocates nothing and reads only what the parent prepared in ChildPlan.
// tests/test_process_spawn_child_path.py checks the calls in this section.
//
// execvp is not async-signal-safe, so the parent does its PATH search: it
// builds every candidate file and the `/bin/sh` argv for each, and the child
// only calls execve on them.

struct ChildPlan {
  char *const *argv;
  char *const *envp;
  // The files to try, and the /bin/sh argv for each one (exec_candidates).
  const char *const *candidates;
  char *const *const *shell_argvs;
  size_t candidate_count;
  const char *working_directory;
  int stdio_sources[3];  // the pipe ends for descriptors 0, 1 and 2
  int status;            // the write end of the status pipe
};

// Sends the failing call and its errno to the parent, then exits 127. The
// child cannot format the errno: strerror is not async-signal-safe.
[[noreturn]] void exit_child(int status, ChildCall call) {
  const ChildFailure failure{call, errno};
  // Smaller than PIPE_BUF, so the parent reads it in one piece.
  (void)!write(status, &failure, sizeof failure);
  _exit(127);
}

// Puts the three pipe ends on descriptors 0, 1 and 2. A pipe end can already
// have one of these numbers when the parent's own stdio was closed.
void move_stdio(const int (&sources)[3], int status) {
  int moved[3] = {sources[0], sources[1], sources[2]};
  // A source on another target's number would be overwritten by the dup2 of
  // that target, so lift it above stderr first. The copy closes on exec.
  for (int target = 0; target < 3; ++target) {
    if (moved[target] >= 3 || moved[target] == target) continue;
    moved[target] = fcntl(moved[target], F_DUPFD_CLOEXEC, 3);
    if (moved[target] < 0) exit_child(status, ChildCall::Fcntl);
  }
  for (int target = 0; target < 3; ++target) {
    // dup2 onto the same number does nothing and keeps close-on-exec, so
    // clear the flag instead.
    if (moved[target] == target) {
      if (fcntl(target, F_SETFD, 0) != 0) exit_child(status, ChildCall::Fcntl);
    } else if (dup2(moved[target], target) < 0) {
      exit_child(status, ChildCall::Dup2);
    }
  }
  // Every source end closes on exec, so the child keeps none of them.
}

// Tries the candidates as execvp does. It returns only when none of them
// started, with errno set: EACCES when a candidate was denied, else the last
// error. ENOENT and ENOTDIR go on to the next candidate; any other error ends
// the search. A candidate that is not a binary runs under /bin/sh.
void exec_first_candidate(const ChildPlan &plan) {
  bool denied = false;
  errno = ENOENT;
  for (size_t i = 0; i < plan.candidate_count; ++i) {
    execve(plan.candidates[i], plan.argv, plan.envp);
    if (errno == ENOEXEC) {
      execve(kShell, plan.shell_argvs[i], plan.envp);
      return;
    }
    if (errno == EACCES)
      denied = true;
    else if (errno != ENOENT && errno != ENOTDIR)
      return;
  }
  if (denied) errno = EACCES;
}

[[noreturn]] void run_child(const ChildPlan &plan) {
  // Keep every descendant in a group owned by this Process participant. Set
  // the group before all other pre-exec work (#289).
  if (setpgid(0, 0) != 0) exit_child(plan.status, ChildCall::Setpgid);
  move_stdio(plan.stdio_sources, plan.status);
  if (chdir(plan.working_directory) != 0)
    exit_child(plan.status, ChildCall::Chdir);
  // The runner ignores SIGPIPE, and an ignored disposition survives exec.
  // Other dispositions stay as they are: a caught signal resets on exec.
  struct sigaction default_action = {};
  default_action.sa_handler = SIG_DFL;
  sigemptyset(&default_action.sa_mask);
  if (sigaction(SIGPIPE, &default_action, nullptr) != 0)
    exit_child(plan.status, ChildCall::Sigaction);
  exec_first_candidate(plan);
  exit_child(plan.status, ChildCall::Exec);
}

// --- end of the child path ---------------------------------------------------

SpawnedChild spawn_failure(const char *call, int error) {
  SpawnedChild failed;
  failed.failed_call = call;
  failed.error = error;
  return failed;
}

enum class StatusWait { Exec, Failed, Stopped, PollFailed };

// Waits on the status pipe until the child execs or exits; both close the
// child's end. EOF without a report means that exec started, and the child
// set its group before that, so the parent can signal the group at once.
// Only the child calls setpgid: if the parent also calls it, the two calls
// can race on macOS, and both can fail with EPERM (#289).
//
// A child can stop before exec, for example on a job-control signal. Each
// poll is short, so `stop_waiting` decides on each pass whether the wait goes
// on. One read follows each poll that shows the pipe ready, so the read never
// blocks: the report is smaller than PIPE_BUF and arrives in one piece.
StatusWait wait_for_status(int status,
                           const std::function<bool()> &stop_waiting,
                           ChildFailure &failure) {
  for (;;) {
    if (stop_waiting && stop_waiting()) return StatusWait::Stopped;
    pollfd descriptor{status, POLLIN, 0};
    const int ready = poll(&descriptor, 1, 10);
    if (ready == 0 || (ready < 0 && errno == EINTR)) continue;
    if (ready < 0) return StatusWait::PollFailed;
    const ssize_t n = read(status, &failure, sizeof failure);
    if (n < 0 && errno == EINTR) continue;
    return n == ssize_t(sizeof failure) ? StatusWait::Failed : StatusWait::Exec;
  }
}

const char *child_call_name(ChildCall call) {
  const auto index = size_t(call);
  return index < std::size(kChildCallNames) ? kChildCallNames[index]
                                            : "child setup";
}

// Collects a child that exited after its failure report, or that was killed.
void reap(pid_t pid) {
  while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {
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

SpawnedChild spawn_child(const ChildLaunch &launch,
                         const std::function<bool()> &stop_waiting) {
  const std::vector<char *> argv = null_terminated(launch.argv);
  const std::vector<char *> envp = null_terminated(launch.environment);
  const std::vector<std::string> candidates = exec_candidates(
      launch.argv.empty() ? std::string() : launch.argv[0], launch.environment);
  const std::vector<std::vector<char *>> shells =
      shell_argvs(candidates, launch.argv);
  std::vector<const char *> candidate_paths;
  std::vector<char *const *> shell_argv_pointers;
  for (size_t i = 0; i < candidates.size(); ++i) {
    candidate_paths.push_back(candidates[i].c_str());
    shell_argv_pointers.push_back(shells[i].data());
  }

  // A failed pipe or fork returns at once; each Pipe closes its own ends.
  Pipe to_child, from_child, child_errors, status;
  for (Pipe *pipe_ends : {&to_child, &from_child, &child_errors, &status})
    if (const char *failed = open_pipe(*pipe_ends))
      return spawn_failure(failed, errno);

  const ChildPlan plan{argv.data(),
                       envp.data(),
                       candidate_paths.data(),
                       shell_argv_pointers.data(),
                       candidates.size(),
                       launch.working_directory.c_str(),
                       {to_child.read.get(), from_child.write.get(),
                        child_errors.write.get()},
                       status.write.get()};
  const pid_t pid = fork();
  if (pid < 0) return spawn_failure("fork", errno);
  if (pid == 0) run_child(plan);

  status.write.reset();
  ChildFailure failure{};
  switch (wait_for_status(status.read.get(), stop_waiting, failure)) {
    case StatusWait::Exec:
      break;
    case StatusWait::Failed:
      reap(pid);
      return spawn_failure(child_call_name(failure.call), failure.error);
    case StatusWait::Stopped: {
      // The child did not exec, so it has no descendants to signal.
      kill(pid, SIGKILL);
      reap(pid);
      SpawnedChild stopped;
      stopped.stopped = true;
      return stopped;
    }
    case StatusWait::PollFailed: {
      const int error = errno;
      kill(pid, SIGKILL);
      reap(pid);
      return spawn_failure("poll", error);
    }
  }
  SpawnedChild child;
  child.pid = pid;
  child.stdin_fd = to_child.write.release();
  child.stdout_fd = from_child.read.release();
  child.stderr_fd = child_errors.read.release();
  return child;  // The child's ends close with their Pipe.
}

}  // namespace sil
