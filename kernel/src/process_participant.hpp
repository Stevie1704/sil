#pragma once

#include <sys/types.h>

#include <chrono>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "sil/clock_region.h"

#include "channel_arenas.hpp"
#include "engine.hpp"
#include "mapped_region.hpp"

namespace sil {

class ChildProcessGroup;
class OwnedDirectory;

// One Process participant's child: its lifetime, its working directory, its
// half of the step protocol, and the virtual clock it reads time from.
//
// The normative JSON-lines step protocol is specified in
// docs/step-protocol.md. This endpoint is fully sequential, so a process
// participant cannot make execution order nondeterministic between requests.
//
// The Arena layout is a separate type (ChannelArenas): it is the binary
// contract the child maps, and it holds without a child process. The step-line
// representation stays a seam private to this implementation, per issue #41 —
// this class is a deep module behind four declarations, and its step protocol
// is not a second public interface.
class ProcessParticipant {
 public:
  ProcessParticipant(Engine &engine, const std::string &name,
                     const PreparedProcessSpec &spec,
                     std::optional<std::chrono::milliseconds>
                         participant_timeout,
                     RunBoundaryLimits limits = {});
  ~ProcessParticipant();

  ProcessParticipant(const ProcessParticipant &) = delete;
  ProcessParticipant &operator=(const ProcessParticipant &) = delete;

  void step(uint64_t now_ns);
  void shutdown();

 private:
  using Clock = std::chrono::steady_clock;

  // Reaps the child and releases its regions, and answers its wait status.
  // The child gets a short fixed grace before the group escalation. This is
  // the cleanup of a failed Run and of the destructor.
  int terminate_child();

  // How the bounded wait of `shutdown` for the direct child ended.
  // Failed: a system call of the wait failed; the child gets no more time.
  enum class ExitWait { Exited, TimedOut, Interrupted, Failed };
  // The system call that ended the wait with ExitWait::Failed, and its errno.
  struct FailedCall {
    const char *call = nullptr;
    int error = 0;
  };
  struct ShutdownExit {
    ExitWait waited;
    int wait_status;
    FailedCall failed;
  };
  // Sends `shutdown`, waits for the child within the deadline, then reaps
  // the group and releases the child's resources.
  ShutdownExit stop_child();
  // Throws the failure for an interrupted wait, a missed deadline, a non-zero
  // exit status or a signal. A clean exit returns.
  void check_shutdown_exit(const ShutdownExit &ended);
  // Writes the shutdown line, best effort, and closes the child's stdin.
  ChildProcessGroup send_shutdown();
  // Waits for the direct child to exit until `deadline`, or without a limit.
  // Discards the child's stdout and drains its stderr while it waits.
  ExitWait wait_for_exit(ChildProcessGroup &group,
                         const std::optional<Clock::time_point> &deadline,
                         FailedCall &failed);
  // Reads stdout once and drops the bytes. Closes it at end of file. Returns
  // the errno of a failed read, or 0.
  int discard_stdout();
  // Closes the runner's end of the child's stdout. Call it before the group
  // is reaped.
  void close_stdout();
  // After the group is reaped: drains and closes the child's stderr and
  // releases the child's regions and working directory.
  void release_child(ChildProcessGroup &group);
  // The `--participant-timeout-ms` deadline from now; absent without one.
  std::optional<Clock::time_point> deadline_from_now() const;
  // `step_time` is absent for the initialization response and otherwise
  // contains the virtual time of the Step request. One deadline covers the
  // write of the request and the read of its response.
  std::string request_response(const std::string &line,
                               std::optional<uint64_t> step_time);
  // Writes the request; it waits for a full pipe as `wait_for` does.
  void send_line(const std::string &line,
                 const std::optional<Clock::time_point> &deadline,
                 std::optional<uint64_t> step_time);
  std::string read_line(
      const std::optional<Clock::time_point> &deadline,
      std::optional<uint64_t> step_time);
  // Waits until `fd` reports `events`, and drains the child's stderr while it
  // waits. Throws the timeout failure at `deadline`, and a RunError when a
  // termination signal arrives.
  void wait_for(int fd, short events,
                const std::optional<Clock::time_point> &deadline,
                std::optional<uint64_t> step_time);
  ParticipantRunError timeout_failure(std::optional<uint64_t> step_time);
  // Called before each request after the first: stdout data that no request
  // asked for is a protocol failure of the last response. It does not wait,
  // so a line that arrives later is still read as the next answer.
  void reject_unrequested_output();
  // The protocol failure for data after the last response line.
  ParticipantRunError extra_response_data();
  // Sends one request and parses its response line. A line that is not JSON
  // is a Step protocol violation.
  nlohmann::json exchange(const std::string &line,
                          std::optional<uint64_t> step_time);

  // Forwards what the child wrote to stderr since the last call to the
  // runner's stderr, and keeps its tail for the failure report. Never blocks.
  void drain_stderr();
  // Waits up to 10 ms for child stderr, so the runner can drain it while it
  // waits for the child to exit.
  void wait_draining_stderr();
  // The facts of a failure of this Participant, as of the last Step sent.
  ParticipantRunError failure(FailureCategory category,
                              const std::string &message,
                              std::optional<int> wait_status = std::nullopt);
  // Reaps a child that closed its end of the protocol, and describes how it
  // ended. Every "exited unexpectedly" diagnostic is made here.
  ParticipantRunError unexpected_exit();
  // A failed system call on this Participant's pipes, with its system error.
  // `call` names the call, for example "poll" or "read stdout". The child may
  // still run, so this is a Run failure, not an exit.
  ParticipantRunError system_call_failure(const std::string &call, int error);
  // "Step <i> at virtual time <t> ns" for the last Step sent. Only valid
  // after the first Step.
  std::string last_step() const;
  // " during <last_step()>", or " during initialization".
  std::string step_context() const;

  Engine &engine_;
  std::string name_;
  uint64_t period_ns_;
  // Subscriber routes in the participant's declared Channel order.
  std::vector<std::pair<std::string, SubscriberRoute *>> inputs_;
  std::vector<std::string> publishes_;
  int child_stdin_ = -1;
  int child_stdout_ = -1;
  // The child's stderr, piped through the runner so its tail can go into the
  // failure report. -1 once the child has closed it.
  int child_stderr_ = -1;
  std::string stderr_tail_;
  // Steps sent so far, and the virtual time of the last one.
  uint64_t steps_sent_ = 0;
  uint64_t last_step_ns_ = 0;
  pid_t pid_ = -1;
  // The child sets its own process group before it can exec or spawn any
  // descendants. The group ID is therefore the child's PID, and never the
  // runner's process group.
  pid_t process_group_id_ = -1;
  std::string read_buffer_;
  bool alive_ = false;
  std::optional<std::chrono::milliseconds> participant_timeout_;
  RunBoundaryLimits limits_;

  // Kernel-owned directory for this participant. It is created under the Run
  // working directory before fork and removed after the child is reaped,
  // including destruction after a failed Run.
  std::unique_ptr<OwnedDirectory> working_directory_;

  // Virtual clock shim (issue #28). When the participant opts in, the kernel
  // maps a small fixed-layout time region shared with the child, injects the
  // shim preload plus the region path into the child's environment at spawn,
  // and writes the current virtual time into the region before every step so
  // the child's own clock reads return stepped virtual time. Left empty for
  // unshimmed participants; the region unlinks its file when released.
  MappedRegion clock_region_;
  std::string shim_lib_;
  uint64_t epoch_ns_ = 0;
  SleepPolicy sleep_policy_ = SleepPolicy::Immediate;  // issue #52
  ThreadPolicy thread_policy_ = ThreadPolicy::Allow;   // issue #262

  void setup_clock_region();
  // The child's environment entries that name the region and preload the
  // shim, built in the parent before fork.
  std::vector<std::string> shim_environment() const;
  void write_clock_region(uint64_t now_ns);

  // Channel Arenas (issue #35). Created before fork so the child reaches the
  // same regions at load; empty for participants with no arena-backed Channel.
  // This class translates the Manifest into Arenas and names them to the child
  // in the init line; only the codec moves payloads through them afterwards.
  ChannelArenas arenas_;

  struct StepInput {
    std::string channel;
    uint64_t publish_ns;
    std::vector<uint8_t> bytes;
  };

  struct StepOutput {
    std::string channel;
    std::vector<uint8_t> bytes;
  };

  // Checks the answer to `init` and returns the protocol level the child
  // announces. A line of the wrong JSON shape is a protocol failure.
  int decode_ready(const nlohmann::json &ready);

  // Checks a step_done line against the Step protocol and the size guards,
  // and decodes its outputs. Publishing them is the caller's job, so a route
  // capacity failure is never reported as this Participant's protocol fault.
  std::vector<StepOutput> decode_step_done(const nlohmann::json &done,
                                           uint64_t now_ns);

  // Publishes one decoded output. A PublishError (a wrong-size output or a
  // full route with policy `fail`) keeps the `run` category but gets this
  // Participant and its Step in the failure report.
  void publish_output(const StepOutput &output);

  // Private step-scoped codec seam (issue #41), with inline and Arena as
  // adapters behind it. `encode_inputs` receives the complete input set
  // already merged in global publish order and never reorders it. It fills the
  // declared Arena slots per Channel in that Step and uses the inline
  // representation for every excess Message. `decode_outputs` honours the
  // field present on each output (`shm_seq` or `data`) rather than inferring
  // Transport from the Channel declaration. Arena setup failures remain
  // ManifestError; stale-seq and capacity violations remain RunError.
  //
  // It reaches the child through nothing but `arenas_` and the negotiated
  // protocol level, so the seam carries no back-reference to this class.
  class StepCodec;

  // Built after the init handshake, so it holds the negotiated protocol level
  // by value rather than watching this class's.
  std::unique_ptr<StepCodec> codec_;
  static constexpr int kSingleSlotProtocol = 1;
  static constexpr int kIndexedSlotsProtocol = 2;
  // Negotiated Step protocol; an absent ready echo selects the legacy level.
  int protocol_ = kSingleSlotProtocol;

  // Creates an Arena for every arena-backed Channel in `spec`, sized from the
  // schema byte_size, and rejects a Channel declared in both directions.
  // Throws ManifestError (exit 2) on any create failure so an environment
  // problem is distinguishable from a run/test failure.
  void setup_arenas(const ProcessSpec &spec);
};

}  // namespace sil
