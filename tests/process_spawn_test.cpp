#include "process_spawn.hpp"

#include "inherited_descriptors.hpp"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using sil::ChildLaunch;
using sil::SpawnedChild;

std::string probe_path;

void check(bool condition, const std::string &message) {
  if (!condition) throw std::runtime_error(message);
}

bool contains(const std::string &text, const std::string &part) {
  return text.find(part) != std::string::npos;
}

std::string read_all(int fd) {
  std::string text;
  char buffer[4096];
  for (;;) {
    const ssize_t n = read(fd, buffer, sizeof buffer);
    if (n < 0 && errno == EINTR) continue;
    if (n <= 0) break;
    text.append(buffer, size_t(n));
  }
  close(fd);
  return text;
}

struct Finished {
  std::string out;
  std::string err;
  int status = 0;
};

// Gives the child `input` on stdin, then collects its output and status.
Finished finish(const SpawnedChild &child, const std::string &input) {
  check(child.pid > 0, std::string("spawn failed in ") +
                           (child.failed_call ? child.failed_call : "?") +
                           ": " + std::strerror(child.error));
  check(write(child.stdin_fd, input.data(), input.size()) ==
            ssize_t(input.size()),
        "cannot write the child's stdin");
  close(child.stdin_fd);
  Finished finished;
  finished.out = read_all(child.stdout_fd);
  finished.err = read_all(child.stderr_fd);
  check(waitpid(child.pid, &finished.status, 0) == child.pid,
        "cannot reap the child");
  return finished;
}

ChildLaunch probe_launch() {
  return ChildLaunch{{probe_path}, sil::environment_with({}), "/"};
}

void check_probe_output(const Finished &probe) {
  check(WIFEXITED(probe.status) && WEXITSTATUS(probe.status) == 0,
        "the probe failed: " + probe.err);
  check(contains(probe.out, "sigpipe=default\n"),
        "SIGPIPE is not default in the child: " + probe.out);
  check(contains(probe.out, "fds=0,1,2\n"),
        "the child got other descriptors than 0, 1 and 2: " + probe.out);
  check(contains(probe.out, "stdin=hello\n"),
        "the child did not read its stdin: " + probe.out);
  check(probe.err == "stderr works\n",
        "the child's stderr did not arrive: " + probe.err);
}

void test_a_child_starts_with_default_sigpipe_and_only_stdio() {
  // The runner ignores SIGPIPE; the child must not inherit that.
  signal(SIGPIPE, SIG_IGN);
  check_probe_output(finish(sil::spawn_child(probe_launch()), "hello\n"));
}

void test_a_child_gets_working_stdio_when_the_parent_has_none() {
  // With 0, 1 and 2 closed, the pipes take those numbers, and some pipe
  // ends already sit on their target descriptor.
  int saved[3];
  for (int fd = 0; fd < 3; ++fd) {
    saved[fd] = fcntl(fd, F_DUPFD_CLOEXEC, 10);
    check(saved[fd] >= 0, "cannot save a standard descriptor");
    close(fd);
  }
  const SpawnedChild child = sil::spawn_child(probe_launch());
  // Move the parent ends away before the standard descriptors come back.
  SpawnedChild moved = child;
  if (child.pid > 0) {
    moved.stdin_fd = fcntl(child.stdin_fd, F_DUPFD_CLOEXEC, 10);
    moved.stdout_fd = fcntl(child.stdout_fd, F_DUPFD_CLOEXEC, 10);
    moved.stderr_fd = fcntl(child.stderr_fd, F_DUPFD_CLOEXEC, 10);
    close(child.stdin_fd);
    close(child.stdout_fd);
    close(child.stderr_fd);
  }
  for (int fd = 0; fd < 3; ++fd) {
    dup2(saved[fd], fd);
    close(saved[fd]);
  }
  check_probe_output(finish(moved, "hello\n"));
}

void test_the_child_gets_the_prepared_environment() {
  setenv("SIL_SPAWN_TEST", "inherited", 1);
  ChildLaunch launch{{"env"},
                     sil::environment_with({"SIL_SPAWN_TEST=prepared",
                                            "SIL_SPAWN_ADDED=added"}),
                     "/"};
  const Finished env = finish(sil::spawn_child(launch), "");
  check(WIFEXITED(env.status) && WEXITSTATUS(env.status) == 0,
        "env failed: " + env.err);
  check(contains(env.out, "SIL_SPAWN_TEST=prepared\n") &&
            !contains(env.out, "SIL_SPAWN_TEST=inherited"),
        "an override did not replace the inherited value: " + env.out);
  check(contains(env.out, "SIL_SPAWN_ADDED=added\n"),
        "an added variable is missing: " + env.out);
  check(contains(env.out, "PATH="), "the inherited PATH is missing");
}

void check_child_failure(const SpawnedChild &child, const char *call,
                         int error) {
  check(child.pid == -1, std::string("spawn succeeded, expected a ") + call +
                             " failure");
  check(child.failed_call && std::string(child.failed_call) == call,
        std::string("the failure does not name ") + call + ": " +
            (child.failed_call ? child.failed_call : "nothing"));
  check(child.error == error, "the failure has errno " +
                                  std::to_string(child.error) + ", not " +
                                  std::to_string(error));
  // The spawn reaped the failed child.
  check(waitpid(-1, nullptr, WNOHANG) == -1 && errno == ECHILD,
        "a failed child is not reaped");
}

void test_a_command_that_cannot_be_executed_reports_exec_and_errno() {
  ChildLaunch launch{{"/nonexistent/sil-spawn-test"},
                     sil::environment_with({}), "/"};
  check_child_failure(sil::spawn_child(launch), "exec", ENOENT);
}

void test_a_missing_working_directory_reports_chdir_and_errno() {
  ChildLaunch launch{{probe_path}, sil::environment_with({}),
                     "/nonexistent/sil-spawn-test"};
  check_child_failure(sil::spawn_child(launch), "chdir", ENOENT);
}

int open_descriptor_count(int below) {
  int count = 0;
  for (int fd = 0; fd < below; ++fd)
    if (fcntl(fd, F_GETFD) != -1) ++count;
  return count;
}

void test_a_pipe_failure_closes_every_earlier_pipe() {
  rlimit original{};
  check(getrlimit(RLIMIT_NOFILE, &original) == 0, "getrlimit failed");
  // Leave room for exactly three descriptors: the first pipe opens, the
  // second fails.
  rlim_t limit = 0;
  for (int free_slots = 0; free_slots < 3; ++limit)
    if (fcntl(int(limit), F_GETFD) == -1) ++free_slots;
  const int before = open_descriptor_count(int(limit) + 64);

  rlimit low = original;
  low.rlim_cur = limit;
  check(setrlimit(RLIMIT_NOFILE, &low) == 0, "setrlimit failed");
  const SpawnedChild child = sil::spawn_child(probe_launch());
  check(setrlimit(RLIMIT_NOFILE, &original) == 0, "cannot restore the limit");

  check(child.pid == -1, "spawn succeeded with no free descriptor");
  check(child.failed_call && std::string(child.failed_call) == "pipe",
        "the failure does not name pipe");
  check(child.error == EMFILE, "the failure does not keep errno EMFILE");
  check(open_descriptor_count(int(limit) + 64) == before,
        "a failed spawn left a descriptor open");
}

// A new empty directory for one test.
std::string temporary_directory() {
  const char *tmp = getenv("TMPDIR");
  std::string path = std::string(tmp && *tmp ? tmp : "/tmp") +
                     "/sil_spawn_test_XXXXXX";
  check(mkdtemp(path.data()) != nullptr, "mkdtemp failed");
  return path;
}

void write_file(const std::string &path, const std::string &text,
                mode_t mode) {
  const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC, mode);
  check(fd >= 0, "cannot create " + path);
  check(write(fd, text.data(), text.size()) == ssize_t(text.size()),
        "cannot write " + path);
  close(fd);
  check(chmod(path.c_str(), mode) == 0, "cannot chmod " + path);
}

// The PATH search of execvp, with the PATH of the prepared environment.
void test_a_bare_name_is_found_in_the_prepared_path() {
  const std::string empty = temporary_directory();
  const std::string bin = temporary_directory();
  // No interpreter line: exec fails with ENOEXEC, and the command runs
  // under /bin/sh, as with execvp.
  write_file(bin + "/sil-spawn-script", "echo \"script $1\"\n", 0755);
  ChildLaunch launch{{"sil-spawn-script", "argument"},
                     sil::environment_with({"PATH=" + empty + ":" + bin}),
                     "/"};
  const Finished script = finish(sil::spawn_child(launch), "");
  check(WIFEXITED(script.status) && WEXITSTATUS(script.status) == 0,
        "the script failed: " + script.err);
  check(script.out == "script argument\n",
        "the script did not run under sh: " + script.out);
}

void test_a_path_search_that_finds_only_a_denied_file_reports_eacces() {
  const std::string denied = temporary_directory();
  const std::string empty = temporary_directory();
  write_file(denied + "/sil-spawn-denied", "echo no\n", 0644);
  ChildLaunch launch{{"sil-spawn-denied"},
                     sil::environment_with({"PATH=" + denied + ":" + empty}),
                     "/"};
  check_child_failure(sil::spawn_child(launch), "exec", EACCES);
}

void test_a_name_that_is_in_no_path_entry_reports_enoent() {
  const std::string empty = temporary_directory();
  ChildLaunch launch{{"sil-spawn-missing"},
                     sil::environment_with({"PATH=" + empty}), "/"};
  check_child_failure(sil::spawn_child(launch), "exec", ENOENT);
}

// Set while a test needs a child that stops right after fork, before exec,
// as a child does that a debugger or a job-control signal stops there.
volatile sig_atomic_t stop_after_fork = 0;

void stop_the_forked_child() {
  if (stop_after_fork) raise(SIGSTOP);
}

void test_the_wait_for_exec_ends_when_the_caller_stops_it() {
  check(pthread_atfork(nullptr, nullptr, stop_the_forked_child) == 0,
        "pthread_atfork failed");
  int polls = 0;
  const auto started = std::chrono::steady_clock::now();
  stop_after_fork = 1;
  const SpawnedChild child =
      sil::spawn_child(probe_launch(), [&] { return ++polls > 5; });
  stop_after_fork = 0;
  const auto waited = std::chrono::steady_clock::now() - started;

  check(child.pid == -1, "spawn succeeded with a child that never execs");
  check(child.stopped, "the spawn does not say that the caller stopped it");
  check(polls > 5, "the spawn did not ask the caller while it waited");
  check(waited < std::chrono::seconds(5), "the stopped wait took too long");
  check(waitpid(-1, nullptr, WNOHANG) == -1 && errno == ECHILD,
        "the stopped child is not reaped");
}

}  // namespace

int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "usage: sil_process_spawn_test <spawn probe>\n";
    return 2;
  }
  // The child starts in "/", so the probe needs an absolute path.
  char *absolute = realpath(argv[1], nullptr);
  if (!absolute) {
    std::cerr << "no probe at " << argv[1] << "\n";
    return 2;
  }
  probe_path = absolute;
  free(absolute);
  // As the runner does at start (#431): a descriptor that the test runner
  // left open must not reach the probe.
  if (!sil::close_inherited_descriptors_on_exec()) {
    std::cerr << "cannot mark inherited descriptors close-on-exec\n";
    return 1;
  }
  try {
    test_a_child_starts_with_default_sigpipe_and_only_stdio();
    test_a_child_gets_working_stdio_when_the_parent_has_none();
    test_the_child_gets_the_prepared_environment();
    test_a_command_that_cannot_be_executed_reports_exec_and_errno();
    test_a_missing_working_directory_reports_chdir_and_errno();
    test_a_pipe_failure_closes_every_earlier_pipe();
    test_a_bare_name_is_found_in_the_prepared_path();
    test_a_path_search_that_finds_only_a_denied_file_reports_eacces();
    test_a_name_that_is_in_no_path_entry_reports_enoent();
    // Last: the fork handler that it installs stays installed.
    test_the_wait_for_exec_ends_when_the_caller_stops_it();
  } catch (const std::exception &e) {
    std::cerr << "FAIL: " << e.what() << "\n";
    return 1;
  }
  std::cout << "process spawn tests passed\n";
  return 0;
}
