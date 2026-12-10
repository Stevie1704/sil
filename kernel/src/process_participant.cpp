#include "process_participant.hpp"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <functional>
#include <limits>
#include <map>
#include <stdexcept>
#include <string_view>
#include <utility>

#include <nlohmann/json.hpp>

#include "clock_shim.hpp"
#include "copy_counters.hpp"
#include "owned_directory.hpp"
#include "run_diagnostics.hpp"
#include "run_signal.hpp"

// The clock region is a binary contract with the preloaded shim, which the
// shim checks the same way. A layout change must fail the build on every
// machine class, not change the bytes the shim reads.
static_assert(sizeof(sil_clock_region) == 32,
              "sil_clock_region is four uint64_t fields");
static_assert(offsetof(sil_clock_region, t) == 0);
static_assert(offsetof(sil_clock_region, epoch) == 8);
static_assert(offsetof(sil_clock_region, sleep_policy) == 16);
static_assert(offsetof(sil_clock_region, thread_policy) == 24);

namespace sil {

using nlohmann::json;

namespace {

const char kB64[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string b64_encode(const std::vector<uint8_t> &in) {
  std::string out;
  out.reserve((in.size() + 2) / 3 * 4);
  size_t i = 0;
  for (; i + 3 <= in.size(); i += 3) {
    uint32_t v = in[i] << 16 | in[i + 1] << 8 | in[i + 2];
    out.push_back(kB64[v >> 18]);
    out.push_back(kB64[(v >> 12) & 63]);
    out.push_back(kB64[(v >> 6) & 63]);
    out.push_back(kB64[v & 63]);
  }
  if (i + 1 == in.size()) {
    uint32_t v = in[i] << 16;
    out.push_back(kB64[v >> 18]);
    out.push_back(kB64[(v >> 12) & 63]);
    out += "==";
  } else if (i + 2 == in.size()) {
    uint32_t v = in[i] << 16 | in[i + 1] << 8;
    out.push_back(kB64[v >> 18]);
    out.push_back(kB64[(v >> 12) & 63]);
    out.push_back(kB64[(v >> 6) & 63]);
    out.push_back('=');
  }
  return out;
}

int8_t b64_value(uint8_t ch) {
  static int8_t table[256];
  static bool init = [] {
    for (int i = 0; i < 256; i++) table[i] = -1;
    for (int i = 0; i < 64; i++) table[uint8_t(kB64[i])] = int8_t(i);
    return true;
  }();
  (void)init;
  return table[ch];
}

// Inline payloads are RFC 4648 base64. Padding is optional, but when it is
// there it completes the last 4-character group. The codec adds the Channel.
struct InvalidBase64 : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// The characters before the padding. This checks the length and the padding
// only: a character outside the alphabet, including a '=' before the end,
// is rejected by b64_decode.
size_t b64_data_chars(const std::string &in) {
  size_t padding = 0;
  while (padding < 3 && padding < in.size() &&
         in[in.size() - 1 - padding] == '=')
    ++padding;
  if (padding > 2) throw InvalidBase64("more than two padding characters");
  if (padding > 0 && in.size() % 4 != 0)
    throw InvalidBase64("padding does not end a 4-character group");
  const size_t chars = in.size() - padding;
  if (chars % 4 == 1)
    throw InvalidBase64("length leaves a single character in the last group");
  return chars;
}

// What b64_decode would produce, without decoding and without allocating.
// The budget check runs before the payloads exist, so walking every character
// a second time would put the whole inline decode cost on the line twice; the
// count is arithmetic instead. Every 4 data characters yield 3 bytes, and a
// last group of 2 or 3 characters yields 1 or 2. Splitting the count into
// quotient and remainder keeps the product inside size_t.
size_t b64_decoded_size(const std::string &in) {
  const size_t chars = b64_data_chars(in);
  return chars / 4 * 3 + chars % 4 * 3 / 4;
}

std::vector<uint8_t> b64_decode(const std::string &in) {
  const size_t chars = b64_data_chars(in);
  std::vector<uint8_t> out;
  uint32_t acc = 0;
  int bits = 0;
  for (size_t i = 0; i < chars; ++i) {
    int8_t v = b64_value(uint8_t(in[i]));
    if (v < 0)
      throw InvalidBase64("character " + std::to_string(i) +
                          " is not in the base64 alphabet");
    acc = acc << 6 | uint32_t(v);
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      out.push_back(uint8_t(acc >> bits));
    }
  }
  return out;
}

std::string participant_directory_name(const std::string &name) {
  static constexpr char hex[] = "0123456789abcdef";
  std::string encoded = "participant-";
  encoded.reserve(encoded.size() + name.size() * 2);
  for (const unsigned char ch : name) {
    encoded.push_back(hex[ch >> 4]);
    encoded.push_back(hex[ch & 0x0f]);
  }
  return encoded;
}

// A pipe whose two ends close on exec. A child keeps only the ends that it
// moves onto stdin, stdout and stderr with dup2. No later sibling gets them.
bool close_on_exec_pipe(int fds[2]) {
#ifdef __linux__
  return pipe2(fds, O_CLOEXEC) == 0;
#else
  // macOS has no pipe2. Kernel code forks only from this thread, so a fork
  // between pipe and fcntl can come only from a thread of a Native
  // participant.
  if (pipe(fds) != 0) return false;
  if (fcntl(fds[0], F_SETFD, FD_CLOEXEC) == 0 &&
      fcntl(fds[1], F_SETFD, FD_CLOEXEC) == 0)
    return true;
  close(fds[0]);
  close(fds[1]);
  return false;
#endif
}

// The failure report keeps the last lines of a child's stderr. The byte
// bound keeps a child that never writes a newline from growing the buffer.
constexpr size_t kStderrTailLines = 20;
constexpr size_t kStderrTailBytes = 64 * 1024;

// The longest a protocol wait goes without a check for a termination signal.
constexpr std::chrono::milliseconds kSignalCheckInterval{100};

std::vector<std::string> last_lines(const std::string &text) {
  std::vector<std::string> lines;
  size_t end = text.size();
  if (end > 0 && text[end - 1] == '\n') --end;
  while (end > 0 && lines.size() < kStderrTailLines) {
    const size_t newline = text.rfind('\n', end - 1);
    const size_t start = newline == std::string::npos ? 0 : newline + 1;
    lines.push_back(text.substr(start, end - start));
    if (newline == std::string::npos) break;
    end = newline;
  }
  std::reverse(lines.begin(), lines.end());
  return lines;
}

void forward_to_stderr(const char *data, size_t length) noexcept {
  while (length > 0) {
    const ssize_t n = write(STDERR_FILENO, data, length);
    if (n < 0 && errno == EINTR) continue;
    if (n <= 0) return;  // Losing passthrough must not fail the Run.
    data += n;
    length -= size_t(n);
  }
}

}  // namespace

// Owns the direct child's wait status and the process-group escalation policy.
// Descendants cannot be waitpid()'d by the runner, so group existence is the
// observation that keeps their bounded TERM/KILL grace period meaningful.
class ChildProcessGroup {
 public:
  // `wait` passes about 10 ms while the group drains. The owner uses it to
  // keep reading the child's stderr pipe, so a child that writes while it
  // exits cannot block on a full pipe.
  ChildProcessGroup(pid_t pid, pid_t process_group_id,
                    std::function<void()> wait)
      : pid_(pid), process_group_id_(process_group_id),
        wait_(std::move(wait)) {}

  // Gives the child a fixed grace of about 2 s, then escalates.
  int terminate() noexcept {
    (void)reap_within(200);
    return escalate();
  }

  // Ends the group at once with TERM, then KILL. Answers the child's status.
  int escalate() noexcept {
    // Do not signal a group after a clean direct-child reap has already shown
    // it empty: the child PID may be reused after that point. If the group is
    // still present, the child or one of its descendants still owns the ID.
    if (!child_reaped_ || process_group_exists()) signal_group(SIGTERM);

    const bool group_drained = group_drained_within(100);
    if (!child_reaped_ || !group_drained) {
      // Recheck immediately before escalation for the same PID-reuse reason.
      if (process_group_exists()) signal_group(SIGKILL);
      reap_blocking();
      (void)group_drained_within(100);
    }
    return wait_status_;
  }

  // True once the direct child has exited and is reaped. Never blocks.
  bool exited() noexcept { return reap_once(); }

  // What wait4 reported for the reaped child and its waited descendants;
  // null when the child was not reaped or the build does not collect it.
  const rusage *usage() const noexcept {
#ifdef SIL_RUN_DIAGNOSTICS
    if (child_reaped_) return &usage_;
#endif
    return nullptr;
  }

 private:
  pid_t wait_for_child(int options) noexcept {
    for (;;) {
#ifdef SIL_RUN_DIAGNOSTICS
      // The diagnostics runner also keeps the child's resource usage.
      const pid_t result = wait4(pid_, &wait_status_, options, &usage_);
#else
      const pid_t result = waitpid(pid_, &wait_status_, options);
#endif
      if (result < 0 && errno == EINTR) continue;
      return result;
    }
  }

  bool reap_once() noexcept {
    if (child_reaped_) return true;
    if (wait_for_child(WNOHANG) != pid_) return false;
    child_reaped_ = true;
    return true;
  }

  bool reap_within(int centiseconds) noexcept {
    for (int i = 0; i < centiseconds; ++i) {
      if (reap_once()) return true;
      wait_();
    }
    return false;
  }

  bool process_group_exists() const noexcept {
    if (process_group_id_ <= 0) return false;
    for (;;) {
      if (kill(-process_group_id_, 0) == 0) return true;
      if (errno == EINTR) continue;
      // EPERM means the group exists but has no member the runner can probe.
      // Other failures describe an unusable/nonexistent group, not a reason
      // to signal a potentially reused ID.
      return errno == EPERM;
    }
  }

  void signal_group(int signal_number) const noexcept {
    if (process_group_id_ <= 0) return;
    // ESRCH is expected when the group drained between the probe and signal.
    (void)kill(-process_group_id_, signal_number);
  }

  bool group_drained_within(int centiseconds) noexcept {
    for (int i = 0; i < centiseconds; ++i) {
      if (!process_group_exists()) return true;
      (void)reap_once();
      wait_();
    }
    (void)reap_once();
    return !process_group_exists();
  }

  void reap_blocking() noexcept {
    if (child_reaped_) return;
    if (wait_for_child(0) == pid_) child_reaped_ = true;
  }

  pid_t pid_;
  pid_t process_group_id_;
  std::function<void()> wait_;
  int wait_status_ = 0;
  bool child_reaped_ = false;
#ifdef SIL_RUN_DIAGNOSTICS
  rusage usage_{};
#endif
};

// --- step codec (issue #41) -------------------------------------------------
//
// The seam is private to this implementation and scoped to a whole Step, so no
// `begin_step`-style reset appears in its interface. Three normative contracts
// hold here, and docs/step-protocol.md is their written form:
//
//   1. Inputs arrive already merged in global publish order; the codec never
//      reorders them.
//   2. A Channel's declared Arena slots are filled in that order, and every
//      Message past them falls back inline. The receiver never infers
//      Transport from the Channel declaration.
//   3. Arena create failures are Manifest errors (exit 2); stale-seq and
//      capacity violations at run time are Run failures (exit 1). Both are
//      raised by ChannelArenas, which owns the Arena layout.
//
// The codec depends on the Arenas and the negotiated protocol level, never on
// the participant that owns it: the Step line is a pure function of those two
// plus the Messages, which is what keeps this seam honest.
class ProcessParticipant::StepCodec {
 private:
  // The inline representation: the payload base64-encoded into the Step line.
  // The default Transport, and the fallback for every Message a Channel's
  // Arena slots cannot hold.
  class InlineAdapter {
   public:
    static void encode(json &item, const std::vector<uint8_t> &bytes) {
      counters::count(counters::Site::kInlineEncode, bytes.size());
      item["data"] = b64_encode(bytes);
    }

    static size_t decoded_size(const json &item) {
      return b64_decoded_size(
          item.at("data").get_ref<const std::string &>());
    }

    static std::vector<uint8_t> decode(const json &item) {
      std::vector<uint8_t> bytes =
          b64_decode(item.at("data").get_ref<const std::string &>());
      counters::count(counters::Site::kInlineDecode, bytes.size());
      return bytes;
    }
  };

  // The Arena representation: the payload in a slot, named on the Step line by
  // its seq and — once indexed slots are negotiated — its index.
  class ArenaAdapter {
   public:
    ArenaAdapter(ChannelArenas &arenas, int protocol)
        : arenas_(arenas), protocol_(protocol) {}

    // Arena slots this Channel may use at the negotiated level: 0 when it has
    // no Arena, 1 before indexed slots were negotiated.
    size_t available_slots(const std::string &channel) const {
      const size_t declared = arenas_.slots(channel);
      if (declared == 0) return 0;
      return protocol_ >= kIndexedSlotsProtocol ? declared : 1;
    }

    void encode(json &item, const std::string &channel, size_t slot,
                const std::vector<uint8_t> &bytes) {
      if (protocol_ >= kIndexedSlotsProtocol) item["shm_slot"] = slot;
      item["shm_seq"] = arenas_.write(channel, slot, bytes);
    }

    std::string describe(const std::string &channel) const {
      return arenas_.describe(channel);
    }

    std::vector<uint8_t> decode(const json &item, const std::string &channel) {
      const size_t slot = item.value("shm_slot", size_t{0});
      const size_t available = available_slots(channel);
      if (slot >= available)
        throw RunError(arenas_.describe(channel) + ": arena slot " +
                       std::to_string(slot) +
                       " exceeds negotiated slot count " +
                       std::to_string(available));
      std::vector<uint8_t> bytes;
      arenas_.read(channel, slot, item.at("shm_seq").get<uint64_t>(), bytes);
      return bytes;
    }

   private:
    ChannelArenas &arenas_;
    int protocol_;
  };

 public:
  StepCodec(ChannelArenas &arenas, int protocol) : arena_(arenas, protocol) {}

  // The field on the line is authoritative, so the inline budget measures
  // exactly the Messages the decode pass will inline. Both passes ask here.
  static bool is_inline(const json &item) { return !item.contains("shm_seq"); }

  json encode_inputs(const std::vector<StepInput> &messages) {
    json in = json::array();
    // These indices belong to one codec call, so slot reuse is inherently
    // scoped to one Step and cannot leak into the next one.
    std::map<std::string, size_t> next_slot_by_channel;
    for (const StepInput &message : messages) {
      json item = {{"ch", message.channel}, {"t", message.publish_ns}};
      const size_t slot = next_slot_by_channel[message.channel];
      if (slot < arena_.available_slots(message.channel)) {
        next_slot_by_channel[message.channel] = slot + 1;
        arena_.encode(item, message.channel, slot, message.bytes);
      } else {
        InlineAdapter::encode(item, message.bytes);
      }
      in.push_back(std::move(item));
    }
    return in;
  }

  size_t inline_payload_bytes(const json &outputs) const {
    size_t total = 0;
    for (const json &item : outputs) {
      if (!is_inline(item)) continue;
      size_t bytes;
      try {
        bytes = InlineAdapter::decoded_size(item);
      } catch (const InvalidBase64 &e) {
        throw invalid_base64(item, e);
      }
      if (bytes > std::numeric_limits<size_t>::max() - total)
        throw RunError("inline payload byte count overflows size_t");
      total += bytes;
    }
    return total;
  }

  std::vector<StepOutput> decode_outputs(const json &encoded) {
    std::vector<StepOutput> outputs;
    for (const json &item : encoded) {
      StepOutput output;
      output.channel = item.at("ch").get<std::string>();
      // A Channel can legally carry inline fallbacks once its Arena slots
      // are full, so the Transport is read per Message, never per Channel.
      try {
        output.bytes = is_inline(item)
                           ? InlineAdapter::decode(item)
                           : arena_.decode(item, output.channel);
      } catch (const InvalidBase64 &e) {
        throw invalid_base64(item, e);
      }
      outputs.push_back(std::move(output));
    }
    return outputs;
  }

 private:
  RunError invalid_base64(const json &item, const InvalidBase64 &e) const {
    return RunError(arena_.describe(item.at("ch").get<std::string>()) +
                    ": invalid base64 data: " + e.what());
  }

  ArenaAdapter arena_;
};

// --- virtual clock shim wiring (issue #28) ---------------------------------
//
// The kernel owns a small fixed-layout time region (include/sil/clock_region.h)
// per shimmed participant: a memory-mapped temp file it writes and the child's
// preloaded shim maps read-only. The shim has no knowledge of the kernel; the
// only contract is the region layout and the SIL_CLOCK_REGION environment var.

namespace {

uint64_t shim_thread_policy(ThreadPolicy policy) {
  switch (policy) {
    case ThreadPolicy::Report:
      return SIL_THREADS_REPORT;
    case ThreadPolicy::Reject:
      return SIL_THREADS_REJECT;
    case ThreadPolicy::Allow:
      break;
  }
  return SIL_THREADS_ALLOW;
}

}  // namespace

void ProcessParticipant::setup_clock_region() {
  // The child's shim maps the region by path, so the file must stay on the
  // filesystem until the child has mapped it. The region owns that lifetime and
  // unlinks the file when it is released at run end. The failure taxonomy is
  // this call site's: an unmappable clock region is a run failure (exit 1).
  std::string error;
  clock_region_ =
      MappedRegion::create("sil_clock_", sizeof(sil_clock_region), error);
  if (!clock_region_)
    throw RunError("participant '" + name_ + "': clock region: " + error);
  auto *region = static_cast<volatile sil_clock_region *>(clock_region_.base());
  // t is set per step; epoch is fixed for the run. Start frozen at t=0 so the
  // child's load-time reads (before its first step) see run start, not garbage.
  region->t = 0;
  region->epoch = epoch_ns_;
  // Fixed for the run, like epoch: the shim reads it on every sleep call but
  // the kernel writes it once, here (issue #52).
  region->sleep_policy = sleep_policy_ == SleepPolicy::Reject
                             ? SIL_SLEEP_REJECT
                             : SIL_SLEEP_IMMEDIATE;
  region->thread_policy = shim_thread_policy(thread_policy_);

  // Resolve the shim library path here, in the parent: inject_shim_env runs
  // between fork and exec, where allocation and filesystem canonicalization are
  // not async-signal-safe, so nothing heavier than setenv may happen there.
  shim_lib_ = clock_shim_library_path().string();
}

void ProcessParticipant::inject_shim_env() const {
  // Runs in the forked child before exec. Both strings are already built in the
  // parent (setup_clock_region), so this only calls setenv — names the region
  // file and preloads the shim so the child's own POSIX clock reads are
  // interposed. LD_PRELOAD (Linux) / DYLD_INSERT_LIBRARIES (macOS): the same
  // split the shim's unit tests use.
  setenv(SIL_CLOCK_REGION_ENV, clock_region_.path().c_str(), 1);
#if defined(__APPLE__)
  setenv("DYLD_INSERT_LIBRARIES", shim_lib_.c_str(), 1);
#else
  setenv("LD_PRELOAD", shim_lib_.c_str(), 1);
#endif
}

void ProcessParticipant::write_clock_region(uint64_t now_ns) {
  if (!clock_region_) return;
  // epoch is invariant across steps; only t advances.
  static_cast<volatile sil_clock_region *>(clock_region_.base())->t = now_ns;
}

// --- channel arenas (issue #35) ------------------------------
//
// Translating the Manifest into Arenas is this class's job; the Arena layout
// itself, and every read and write through it, belongs to ChannelArenas.
// A create failure is an environment problem, not a bad manifest expressed in
// code — but the issue requires it to surface as a startup Manifest error
// (exit 2), which is why ChannelArenas throws ManifestError there.

void ProcessParticipant::setup_arenas(const ProcessSpec &spec) {
  const Manifest &m = engine_.manifest();

  // One Arena mapping has one writer direction. Supporting the same Channel in
  // both directions requires two mappings in the init shape; do not rely on a
  // third-party participant fully consuming inputs before it starts outputs.
  for (const std::string &ch : spec.publishes) {
    const ChannelSpec *c = m.find_channel(ch);
    if (c && c->transport == Transport::Shm &&
        std::find_if(spec.subscribes.begin(), spec.subscribes.end(),
                     [&ch](const auto &route) {
                       return route.channel == ch;
                     }) !=
            spec.subscribes.end())
      throw ManifestError("participant '" + name_ + "': channel '" + ch +
                          "' cannot be both subscribed and published over "
                          "shm transport");
  }

  auto map_channel = [&](const std::string &ch) {
    const ChannelSpec *c = m.find_channel(ch);
    if (!c || c->transport != Transport::Shm) return;
    arenas_.map(ch, m.schemas.at(c->schema).byte_size, c->slots);
  };
  for (const SubscriberRouteSpec &route : spec.subscribes)
    map_channel(route.channel);
  for (const std::string &ch : spec.publishes) map_channel(ch);
}

ProcessParticipant::ProcessParticipant(Engine &engine, const std::string &name,
                                       const PreparedProcessSpec &spec,
                                       std::optional<std::chrono::milliseconds>
                                           participant_timeout,
                                       RunBoundaryLimits limits)
    : engine_(engine), name_(name), period_ns_(spec.authored.step_period_ns),
      publishes_(spec.authored.publishes), epoch_ns_(engine.manifest().epoch_ns),
      sleep_policy_(spec.authored.sleep),
      thread_policy_(spec.authored.threads), arenas_(name),
      participant_timeout_(participant_timeout), limits_(limits) {
  try {
    // Preparation resolved this vector against the Manifest directory and
    // digested its executable, so the bytes exec loads are the bytes the record
    // names.
    const std::vector<std::string> &command = spec.resolved_command;
    std::string directory_error;
    OwnedDirectory directory = OwnedDirectory::create_child(
        engine.run_working_directory(), participant_directory_name(name),
        directory_error);
    if (!directory)
      throw ManifestError("participant '" + name +
                          "': cannot create working directory: " +
                          directory_error);
    working_directory_ =
        std::make_unique<OwnedDirectory>(std::move(directory));

    for (const SubscriberRouteSpec &route : spec.authored.subscribes)
      inputs_.emplace_back(route.channel, engine.subscribe(name, route));

    // Shimmed participants get a shared time region mapped before fork, so the
    // child can map it read-only at load and the kernel can write virtual time
    // into it before each step. The region path and shim preload are injected
    // into the child's environment below.
    const bool shimmed = spec.authored.shim;
    if (shimmed) setup_clock_region();

    // Create the Arenas before fork so the child inherits nothing but a path it
    // can re-open. Failures anywhere below leave no region behind: a throwing
    // constructor skips this class's destructor but still destroys the members
    // built so far, and each Mapped region releases its own file.
    setup_arenas(spec.authored);
    // A Manifest that declares more than one slot on any Channel needs the
    // indexed-slot level to address the rest of them.
    if (arenas_.max_slots() > 1) protocol_ = kIndexedSlotsProtocol;
    const int offered_protocol = protocol_;

    int to_child[2], from_child[2], child_errors[2], group_ready[2];
    if (!close_on_exec_pipe(to_child) || !close_on_exec_pipe(from_child) ||
        !close_on_exec_pipe(child_errors) || !close_on_exec_pipe(group_ready))
      throw failure(FailureCategory::Spawn,
                    "participant '" + name + "': pipe failed");

    const diagnostics::SpawnTime forked;
    pid_ = fork();
    if (pid_ < 0)
      throw failure(FailureCategory::Spawn,
                    "participant '" + name + "': fork failed");
    if (pid_ == 0) {
      // Keep every descendant in a group owned by this Process participant.
      // Set the group before all other pre-exec work, then tell the parent.
      // A failure uses the same child-start failure path as chdir/exec below.
      close(group_ready[0]);
      if (setpgid(0, 0) != 0) {
        perror("sil: setpgid participant");
        _exit(127);
      }
      (void)!write(group_ready[1], "", 1);
      close(group_ready[1]);
      dup2(to_child[0], STDIN_FILENO);
      dup2(from_child[1], STDOUT_FILENO);
      dup2(child_errors[1], STDERR_FILENO);
      close(to_child[0]);
      close(to_child[1]);
      close(from_child[0]);
      close(from_child[1]);
      close(child_errors[0]);
      close(child_errors[1]);
      if (chdir(working_directory_->path().c_str()) != 0) {
        perror("sil: chdir participant");
        _exit(127);
      }
      if (shimmed) inject_shim_env();
      std::vector<char *> argv;
      // A profiler's launch adapter (sil-run-diagnostics only; null in
      // sil-run). It execs the command, so the PID stays this child's.
      if (const std::string *wrapper = diagnostics::launch_wrapper(name))
        argv.push_back(const_cast<char *>(wrapper->c_str()));
      for (const std::string &arg : command)
        argv.push_back(const_cast<char *>(arg.c_str()));
      argv.push_back(nullptr);
      execvp(argv[0], argv.data());
      perror("sil: exec participant");
      _exit(127);
    }
    // Wait until the child has its group, so nothing can signal the group
    // before it exists. Only the child calls setpgid. If the parent also calls
    // it, the two calls can race on macOS, and both can fail with EPERM
    // (issue #289). EOF instead of the byte means the child exited first.
    // That needs no action here: the next exchange finds the dead child.
    close(group_ready[1]);
    for (;;) {
      char group_ready_byte;
      if (read(group_ready[0], &group_ready_byte, 1) < 0 && errno == EINTR)
        continue;
      break;
    }
    close(group_ready[0]);
    close(to_child[0]);
    close(from_child[1]);
    close(child_errors[1]);
    child_stdin_ = to_child[1];
    // Non-blocking, so a child that stops reading cannot hold the runner in
    // a write: the write waits in the same poll loop as the read.
    (void)fcntl(child_stdin_, F_SETFL,
                fcntl(child_stdin_, F_GETFL) | O_NONBLOCK);
    child_stdout_ = from_child[0];
    // Non-blocking, so draining it never waits for a child that is quiet.
    child_stderr_ = child_errors[0];
    (void)fcntl(child_stderr_, F_SETFL,
                fcntl(child_stderr_, F_GETFL) | O_NONBLOCK);
    // A started child and all its descendants share this group. A child whose
    // setpgid failed exited before exec, so no live participant stays in the
    // runner's group.
    process_group_id_ = pid_;
    alive_ = true;
    diagnostics::process_spawned(name, pid_, forked);

    const Manifest &m = engine.manifest();
    json channels = json::object();
    json schemas = json::object();
    auto add_channel = [&](const std::string &ch, const char *direction) {
      const ChannelSpec *c = m.find_channel(ch);
      json entry = {{"schema", c->schema}, {"direction", direction}};
      // For arena-backed channels, hand the child the arena path + capacity so it maps
      // the same MAP_SHARED region and moves payloads through it. Absent
      // "transport" means inline (the base64/JSON path), keeping existing
      // manifests byte-identical on the wire.
      if (c->transport == Transport::Shm) {
        const ChannelArenas::Layout layout = arenas_.layout(ch);
        entry["transport"] = "shm";
        entry["shm_path"] = layout.path;
        entry["shm_capacity"] = layout.padded_payload_bytes;
        entry["shm_slots"] = layout.slots;
      }
      channels[ch] = entry;
      schemas[c->schema] = json::parse(m.schemas.at(c->schema).canonical_json);
    };
    for (const SubscriberRouteSpec &route : spec.authored.subscribes)
      add_channel(route.channel, "in");
    for (const std::string &ch : spec.authored.publishes)
      add_channel(ch, "out");

    json init = {{"op", "init"},
                 {"name", name},
                 {"protocol", offered_protocol},
                 {"channels", channels},
                 {"schemas", schemas}};
    const json ready = exchange(init.dump(), std::nullopt);
    protocol_ = std::min(offered_protocol, decode_ready(ready));
    codec_ = std::make_unique<StepCodec>(arenas_, protocol_);
  } catch (...) {
    // This intentionally covers every init-path throw, not only timeouts: an
    // object whose child has already been spawned is not fully constructed,
    // so its destructor cannot reap the child. Keep the same cleanup policy
    // used for every later Run failure here.
    (void)terminate_child();
    throw;
  }
}

int ProcessParticipant::decode_ready(const json &ready) {
  try {
    const std::string op = ready.value("op", "");
    // `fail` in answer to `init` is a Manifest error (exit 2), unless the
    // child explicitly marks a failure from its own initialization work as a
    // Run failure (exit 1). The same line after a Step is always a Run
    // failure. See docs/step-protocol.md.
    if (op == "fail") {
      const std::string reason =
          ready.value("reason", "rejected its init line");
      if (ready.value("failure", "") == "run")
        throw failure(FailureCategory::Participant,
                      "participant '" + name_ + "' failed: " + reason);
      throw ManifestError("participant '" + name_ + "': " + reason);
    }
    if (op != "ready")
      throw failure(FailureCategory::Protocol,
                    "participant '" + name_ + "': expected ready, got " +
                        ready.dump());
    if (!ready.contains("protocol")) return kSingleSlotProtocol;
    const json &value = ready.at("protocol");
    if (!value.is_number_integer())
      throw ManifestError("participant '" + name_ +
                          "': ready protocol must be a positive integer");
    const int64_t announced = value.get<int64_t>();
    if (announced < 1 || announced > std::numeric_limits<int>::max())
      throw ManifestError("participant '" + name_ +
                          "': ready protocol must be a positive integer");
    return static_cast<int>(announced);
  } catch (const json::exception &e) {
    throw failure(FailureCategory::Protocol,
                  "participant '" + name_ + "': malformed ready" +
                      step_context() + ": " + e.what());
  }
}

ProcessParticipant::~ProcessParticipant() {
  // Destruction is also the cleanup path after an already-reported RunError,
  // so it reaps the child without inspecting the exit status: a diagnostic
  // thrown from here would replace the original one, and a destructor must
  // not throw at all.
  terminate_child();
}

void ProcessParticipant::step(uint64_t now_ns) {
  reject_unrequested_output();
  // Merge visible inputs across channels in global publish order.
  std::vector<StepInput> messages;
  for (;;) {
    SubscriberRoute *best = nullptr;
    for (auto &[ch, q] : inputs_)
      if (q->visible_at(now_ns) &&
          (!best || q->front_seq() < best->front_seq()))
        best = q;
    if (!best) break;
    PendingMessage msg;
    engine_.take(*best, msg);
    messages.push_back(
        {best->channel(), msg.publish_ns, std::move(msg.bytes)});
  }

  json in = codec_->encode_inputs(messages);

  // Freeze this step's virtual time into the shared region before the child
  // runs, so every clock read inside it (through the shim) returns exactly
  // now_ns until the next step advances it. No-op for unshimmed participants.
  write_clock_region(now_ns);

  json step = {
      {"op", "step"}, {"t", now_ns}, {"dt", period_ns_}, {"in", in}};
  last_step_ns_ = now_ns;
  ++steps_sent_;
  const json done = exchange(step.dump(), now_ns);

  for (StepOutput &output : decode_step_done(done, now_ns))
    publish_output(output);
}

void ProcessParticipant::publish_output(const StepOutput &output) {
  try {
    engine_.publish(name_, output.channel, output.bytes.data(),
                    output.bytes.size());
  } catch (const PublishError &e) {
    // The Engine does not know the Step, so add this participant's facts.
    throw failure(FailureCategory::Run, e.what() + step_context());
  }
}

std::vector<ProcessParticipant::StepOutput>
ProcessParticipant::decode_step_done(const json &done, uint64_t now_ns) {
  try {
    const std::string op = done.value("op", "");
    if (op == "fail")
      throw failure(FailureCategory::Participant,
                    "participant '" + name_ + "' failed: " +
                        done.value("reason", "(no reason)"));
    if (op != "step_done")
      throw failure(FailureCategory::Protocol,
                    "participant '" + name_ + "': expected step_done" +
                        step_context() + ", got " + done.dump());

    static const json kNoOutputs = json::array();
    const json &outputs = done.contains("out") ? done.at("out") : kNoOutputs;
    if (!outputs.is_array())
      throw failure(FailureCategory::Protocol,
                    "participant '" + name_ +
                        "': step_done out must be an array" +
                        step_context());
    if (outputs.size() > limits_.max_step_output_messages)
      throw failure(
          FailureCategory::Guard,
          "participant '" + name_ +
              "': maximum output-Message count per Step exceeded during Step "
              "at virtual time " + std::to_string(now_ns) + " ns: configured " +
              std::to_string(limits_.max_step_output_messages) +
              " Messages, observed " + std::to_string(outputs.size()) +
              " Messages");

    for (const json &out : outputs) {
      std::string ch = out.at("ch").get<std::string>();
      if (std::find(publishes_.begin(), publishes_.end(), ch) ==
          publishes_.end())
        throw failure(FailureCategory::Protocol,
                      "participant '" + name_ +
                          "' failed: published on undeclared channel '" + ch +
                          "'" + step_context());
    }

    const size_t inline_bytes = codec_->inline_payload_bytes(outputs);
    if (inline_bytes > limits_.max_step_inline_payload_bytes)
      throw failure(
          FailureCategory::Guard,
          "participant '" + name_ +
              "': maximum total inline payload bytes per Step exceeded during "
              "Step at virtual time " + std::to_string(now_ns) +
              " ns: configured " +
              std::to_string(limits_.max_step_inline_payload_bytes) +
              " bytes, observed " + std::to_string(inline_bytes) + " bytes");

    return codec_->decode_outputs(outputs);
  } catch (const ParticipantRunError &) {
    throw;
  } catch (const RunError &e) {
    // Invalid base64, stale Arena sequences and capacity violations come
    // from the codec, which knows the Channel but not the Step.
    throw failure(FailureCategory::Protocol, e.what() + step_context());
  } catch (const json::exception &e) {
    throw failure(FailureCategory::Protocol,
                  "participant '" + name_ + "': malformed step_done" +
                      step_context() + ": " + e.what());
  }
}

void ProcessParticipant::send_line(
    const std::string &line, const std::optional<Clock::time_point> &deadline,
    std::optional<uint64_t> step_time) {
  const std::string data = line + "\n";
  size_t off = 0;
  while (off < data.size()) {
    const ssize_t n =
        write(child_stdin_, data.data() + off, data.size() - off);
    if (n >= 0) {
      off += size_t(n);
      continue;
    }
    if (errno == EINTR) continue;
    if (errno != EAGAIN && errno != EWOULDBLOCK) throw unexpected_exit();
    // The pipe is full. The wait does not look at why stdin became ready:
    // a child that is gone gives EPIPE on the next write.
    wait_for(child_stdin_, POLLOUT, deadline, step_time);
  }
}

std::string ProcessParticipant::request_response(
    const std::string &line, std::optional<uint64_t> step_time) {
  // The deadline starts before the write, so it covers the complete exchange.
  const std::optional<Clock::time_point> deadline = deadline_from_now();
  send_line(line, deadline, step_time);
  std::string response = read_line(deadline, step_time);
  // One line answers one request. A byte that arrived with the answer would
  // otherwise be read as the answer to the next request.
  if (!read_buffer_.empty()) throw extra_response_data();
  return response;
}

void ProcessParticipant::reject_unrequested_output() {
  pollfd descriptor{child_stdout_, POLLIN, 0};
  int ready;
  do ready = poll(&descriptor, 1, 0);
  while (ready < 0 && errno == EINTR);
  if (ready < 0)
    throw RunError("participant '" + name_ + "': poll failed");
  // End of file sets only POLLHUP on Linux; the next request finds that exit.
  if (ready == 0 || (descriptor.revents & POLLIN) == 0) return;
  char byte;
  ssize_t n;
  do n = read(child_stdout_, &byte, 1);
  while (n < 0 && errno == EINTR);
  if (n > 0) throw extra_response_data();
}

ParticipantRunError ProcessParticipant::extra_response_data() {
  if (steps_sent_ == 0)
    return failure(FailureCategory::Protocol,
                   "participant '" + name_ +
                       "': extra data after the ready response during "
                       "initialization");
  return failure(FailureCategory::Protocol,
                 "participant '" + name_ +
                     "': extra data after the step_done response of " +
                     last_step());
}

std::optional<ProcessParticipant::Clock::time_point>
ProcessParticipant::deadline_from_now() const {
  if (!participant_timeout_) return std::nullopt;
  const Clock::time_point start = Clock::now();
  const auto max_timeout = std::chrono::duration_cast<
      std::chrono::milliseconds>(Clock::time_point::max() - start);
  // A milliseconds duration can outlive the clock's nanosecond time_point
  // range. Treat that valid CLI value as an effectively unbounded deadline
  // rather than allowing the time_point addition to overflow.
  if (*participant_timeout_ >= max_timeout) return Clock::time_point::max();
  return start +
         std::chrono::duration_cast<Clock::duration>(*participant_timeout_);
}

json ProcessParticipant::exchange(const std::string &line,
                                  std::optional<uint64_t> step_time) {
  const std::string response = request_response(line, step_time);
  try {
    return json::parse(response);
  } catch (const json::parse_error &e) {
    throw failure(FailureCategory::Protocol,
                  "participant '" + name_ + "': response is not JSON" +
                      step_context() + ": " + e.what());
  }
}

std::string ProcessParticipant::read_line(
    const std::optional<Clock::time_point> &deadline,
    std::optional<uint64_t> step_time) {
  const auto line_limit = [&](size_t observed) -> ParticipantRunError {
    if (!step_time)
      return failure(FailureCategory::Guard,
          "participant '" + name_ +
          "': maximum protocol line length exceeded while waiting for "
          "initialization ready response: configured " +
          std::to_string(limits_.max_protocol_line_bytes) +
          " bytes, observed " + std::to_string(observed) + " bytes");
    return failure(FailureCategory::Guard,
        "participant '" + name_ +
        "': maximum protocol line length exceeded during Step at virtual "
        "time " + std::to_string(*step_time) + " ns: configured " +
        std::to_string(limits_.max_protocol_line_bytes) +
        " bytes, observed " + std::to_string(observed) + " bytes");
  };

  const auto over_limit_observed = [&](size_t base, size_t added) {
    if (base > std::numeric_limits<size_t>::max() - added)
      return std::numeric_limits<size_t>::max();
    return base + added;
  };

  // Inspect the bytes before appending them. The local read buffer is fixed at
  // 4 KiB, but a participant cannot make the persistent response buffer grow
  // beyond the configured line limit while it withholds the newline.
  const auto append_checked = [&](const char *data, size_t length) {
    size_t chunk_start = 0;
    bool first_line = true;
    for (;;) {
      const size_t newline =
          std::string_view(data + chunk_start, length - chunk_start)
              .find('\n');
      if (newline == std::string_view::npos) {
        const size_t base = first_line ? read_buffer_.size() : 0;
        if (base > limits_.max_protocol_line_bytes ||
            length - chunk_start >
                limits_.max_protocol_line_bytes - base)
          throw line_limit(over_limit_observed(base, length - chunk_start));
        break;
      }

      const size_t base = first_line ? read_buffer_.size() : 0;
      if (base > limits_.max_protocol_line_bytes ||
          newline > limits_.max_protocol_line_bytes - base)
        throw line_limit(over_limit_observed(base, newline));
      first_line = false;
      chunk_start += newline + 1;
      if (chunk_start == length) break;
    }
    read_buffer_.append(data, length);
  };

  for (;;) {
    size_t nl = read_buffer_.find('\n');
    if (nl != std::string::npos) {
      std::string line = read_buffer_.substr(0, nl);
      read_buffer_.erase(0, nl + 1);
      return line;
    }

    wait_for(child_stdout_, POLLIN, deadline, step_time);

    char buf[4096];
    ssize_t n = read(child_stdout_, buf, sizeof buf);
    if (n < 0 && errno == EINTR) {
      if (run_interrupted()) throw RunError(run_interrupt_message());
      continue;
    }
    if (n <= 0) throw unexpected_exit();
    append_checked(buf, size_t(n));
  }
}

ParticipantRunError ProcessParticipant::timeout_failure(
    std::optional<uint64_t> step_time) {
  if (!step_time)
    return failure(FailureCategory::Timeout,
                   "participant '" + name_ +
                       "': timeout waiting for initialization ready "
                       "response");
  return failure(FailureCategory::Timeout,
      "participant '" + name_ +
      "': timeout waiting for step_done response during Step at virtual "
      "time " +
      std::to_string(*step_time) + " ns");
}

void ProcessParticipant::wait_for(
    int fd, short events, const std::optional<Clock::time_point> &deadline,
    std::optional<uint64_t> step_time) {
  for (;;) {
    // Checked on each pass, not only on EINTR: a signal that interrupts a
    // partly completed write gives a short count, not EINTR.
    if (run_interrupted()) throw RunError(run_interrupt_message());

    // Without a deadline the runner waits for as long as the child takes.
    // Each poll is still bounded: a signal that arrives after the check above
    // and before poll starts does not interrupt it, so the next pass sees it.
    auto wait = kSignalCheckInterval;
    if (deadline) {
      const Clock::duration remaining = *deadline - Clock::now();
      if (remaining <= Clock::duration::zero())
        throw timeout_failure(step_time);
      auto remaining_ms =
          std::chrono::duration_cast<std::chrono::milliseconds>(remaining);
      if (remaining_ms.count() == 0) remaining_ms = std::chrono::milliseconds(1);
      wait = std::min(wait, remaining_ms);
    }

    // The stderr pipe is watched too: a child that fills it while the runner
    // waits only for `fd` would block forever. poll ignores the stderr entry
    // once that pipe is closed (-1).
    pollfd descriptors[2] = {{fd, events, 0}, {child_stderr_, POLLIN, 0}};
    const int ready = poll(descriptors, 2, static_cast<int>(wait.count()));
    // The top of the loop decides between a timeout and another wait.
    if (ready == 0 || (ready < 0 && errno == EINTR)) continue;
    if (ready < 0)
      throw RunError("participant '" + name_ + "': poll failed");
    if (descriptors[1].revents != 0) drain_stderr();
    if (descriptors[0].revents != 0) return;
  }
}

void ProcessParticipant::drain_stderr() {
  while (child_stderr_ >= 0) {
    char buf[4096];
    const ssize_t n = read(child_stderr_, buf, sizeof buf);
    if (n < 0 && errno == EINTR) continue;
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
    if (n <= 0) {
      close(child_stderr_);
      child_stderr_ = -1;
      return;
    }
    forward_to_stderr(buf, size_t(n));
    stderr_tail_.append(buf, size_t(n));
    if (stderr_tail_.size() > 2 * kStderrTailBytes)
      stderr_tail_.erase(0, stderr_tail_.size() - kStderrTailBytes);
  }
}

void ProcessParticipant::wait_draining_stderr() {
  if (child_stderr_ < 0) {
    usleep(10000);
    return;
  }
  pollfd descriptor{child_stderr_, POLLIN, 0};
  if (poll(&descriptor, 1, 10) > 0) drain_stderr();
}

ParticipantRunError ProcessParticipant::failure(
    FailureCategory category, const std::string &message,
    std::optional<int> wait_status) {
  drain_stderr();
  FailureFacts facts;
  facts.category = category;
  facts.participant = name_;
  if (wait_status && WIFEXITED(*wait_status))
    facts.exit_status = WEXITSTATUS(*wait_status);
  if (wait_status && WIFSIGNALED(*wait_status))
    facts.signal = WTERMSIG(*wait_status);
  if (steps_sent_ > 0) {
    facts.virtual_time_ns = last_step_ns_;
    facts.step_index = steps_sent_ - 1;
  }
  facts.stderr_tail = last_lines(stderr_tail_);
  return ParticipantRunError(message, std::move(facts));
}

ParticipantRunError ProcessParticipant::unexpected_exit() {
  const int wait_status = terminate_child();
  std::string how = "exited unexpectedly";
  if (WIFEXITED(wait_status))
    how += " with status " + std::to_string(WEXITSTATUS(wait_status));
  else if (WIFSIGNALED(wait_status))
    how = "was terminated unexpectedly by signal " +
          std::to_string(WTERMSIG(wait_status));
  return failure(FailureCategory::Exit,
                 "participant '" + name_ + "' " + how + step_context(),
                 wait_status);
}

std::string ProcessParticipant::last_step() const {
  return "Step " + std::to_string(steps_sent_ - 1) + " at virtual time " +
         std::to_string(last_step_ns_) + " ns";
}

std::string ProcessParticipant::step_context() const {
  if (steps_sent_ == 0) return " during initialization";
  return " during " + last_step();
}

int ProcessParticipant::terminate_child() {
  if (!alive_) return 0;
  ChildProcessGroup group = send_shutdown();
  return reap_child(group, /*grace=*/true);
}

ChildProcessGroup ProcessParticipant::send_shutdown() {
  alive_ = false;
  json bye = {{"op", "shutdown"}};
  std::string data = bye.dump() + "\n";
  // Best effort: the child may be gone, or its pipe may be full. The pipe is
  // non-blocking, so this write cannot block. After a partial Step write the
  // child reads a corrupt line instead; the group escalation ends it.
  (void)!write(child_stdin_, data.data(), data.size());
  close(child_stdin_);
  child_stdin_ = -1;
  return ChildProcessGroup(pid_, process_group_id_, [this] {
    try {
      wait_draining_stderr();
    } catch (...) {
      // Keeping the tail can fail to allocate; the wait must go on.
    }
  });
}

ProcessParticipant::ExitWait ProcessParticipant::wait_for_exit(
    ChildProcessGroup &group,
    const std::optional<Clock::time_point> &deadline) {
  for (;;) {
    if (group.exited()) return ExitWait::Exited;
    if (run_interrupted()) return ExitWait::Interrupted;
    // Without a deadline the wait has no limit, as for `init` and `step`.
    auto wait = std::chrono::milliseconds(10);
    if (deadline) {
      const Clock::duration remaining = *deadline - Clock::now();
      if (remaining <= Clock::duration::zero()) return ExitWait::TimedOut;
      wait = std::min(
          wait, std::chrono::ceil<std::chrono::milliseconds>(remaining));
    }
    // No descriptor tells when the child exits, so each pass polls for at
    // most 10 ms. Stdout stays open: a child that writes during shutdown
    // must not get EPIPE. poll ignores a closed (-1) entry.
    pollfd descriptors[2] = {{child_stdout_, POLLIN, 0},
                             {child_stderr_, POLLIN, 0}};
    const int ready = poll(descriptors, 2, static_cast<int>(wait.count()));
    if (ready <= 0) continue;
    if (descriptors[0].revents != 0) discard_stdout();
    if (descriptors[1].revents != 0) drain_stderr();
  }
}

void ProcessParticipant::discard_stdout() {
  while (child_stdout_ >= 0) {
    char buf[4096];
    const ssize_t n = read(child_stdout_, buf, sizeof buf);
    if (n < 0 && errno == EINTR) continue;
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
    if (n <= 0) {
      close(child_stdout_);
      child_stdout_ = -1;
      return;
    }
  }
}

int ProcessParticipant::reap_child(ChildProcessGroup &group, bool grace) {
  if (child_stdout_ >= 0) {
    close(child_stdout_);
    child_stdout_ = -1;
  }
  const int wait_status = grace ? group.terminate() : group.escalate();
  diagnostics::process_reaped(name_, pid_, group.usage());
  // Whatever the child wrote before it exited is forwarded and kept here.
  // A descendant that escaped the group can hold the pipe open, so this read
  // does not wait for end of file.
  try {
    drain_stderr();
  } catch (...) {
  }
  if (child_stderr_ >= 0) {
    close(child_stderr_);
    child_stderr_ = -1;
  }
  // Release the regions at run end rather than at destruction, so a finished
  // run leaves nothing in the temp directory even while the engine still holds
  // the participant. Both releases are the owning type's destructor.
  arenas_.release();
  clock_region_ = MappedRegion();
  working_directory_.reset();
  return wait_status;
}

void ProcessParticipant::shutdown() {
  if (!alive_) return;
  reject_unrequested_output();
  // The bound starts before the shutdown line, as a Step deadline does.
  const std::optional<Clock::time_point> deadline = deadline_from_now();
  ChildProcessGroup group = send_shutdown();
  const ExitWait waited = wait_for_exit(group, deadline);
  // The child already had its time: a late child is ended at once.
  const int wait_status =
      reap_child(group, /*grace=*/waited == ExitWait::Exited);
  if (waited == ExitWait::Interrupted)
    throw RunError(run_interrupt_message());
  const std::string after_step =
      steps_sent_ == 0 ? "" : " after " + last_step();
  if (waited == ExitWait::TimedOut)
    throw failure(FailureCategory::Timeout,
                  "participant '" + name_ + "' did not exit within " +
                      std::to_string(participant_timeout_->count()) +
                      " ms after shutdown" + after_step,
                  wait_status);
  const std::string when = " at shutdown" + after_step;
  if (WIFEXITED(wait_status) && WEXITSTATUS(wait_status) != 0)
    throw failure(FailureCategory::Exit,
                  "participant '" + name_ + "' exited with status " +
                      std::to_string(WEXITSTATUS(wait_status)) + when,
                  wait_status);
  if (WIFSIGNALED(wait_status))
    throw failure(FailureCategory::Exit,
                  "participant '" + name_ + "' terminated by signal " +
                      std::to_string(WTERMSIG(wait_status)) + when,
                  wait_status);
}

}  // namespace sil
