#include "run_diagnostics.hpp"

#ifdef SIL_RUN_DIAGNOSTICS

#include <fcntl.h>
#include <pthread.h>
#include <sys/stat.h>
#ifdef __linux__
#include <sys/syscall.h>
#endif
#include <sys/utsname.h>
#include <unistd.h>
#ifdef __APPLE__
#include <sys/sysctl.h>
#endif

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "diagnostics_stats.hpp"
#include "observation_log.hpp"
#include "resource_usage.hpp"
#include "replayer.hpp"
#include "run_signal.hpp"

namespace sil::diagnostics {

namespace {

using nlohmann::json;
namespace fs = std::filesystem;

constexpr int kReportVersion = 1;
constexpr int kCollectorVersion = 2;
// The reservoir seeds are fixed, so two reports of the same Run retain the
// same sample positions; each distribution adds its ordinal.
constexpr uint64_t kBaseSeed = 0x53494C4449414731ULL;  // "SILDIAG1"

// The unit of ru_maxrss, or none on a host this collector does not support.
#if defined(__linux__)
constexpr std::optional<MaxRssUnit> kMaxRssUnit = MaxRssUnit::Kibibytes;
#elif defined(__APPLE__)
constexpr std::optional<MaxRssUnit> kMaxRssUnit = MaxRssUnit::Bytes;
#else
constexpr std::optional<MaxRssUnit> kMaxRssUnit;
#endif

const char *const kPhaseNames[] = {
    "preflight_ns", "setup_ns", "scheduled_execution_ns", "shutdown_ns",
    "recording_finalization_ns",
};
static_assert(sizeof kPhaseNames / sizeof *kPhaseNames ==
              size_t(Phase::kCount));
const char *const kPhaseRecordNames[] = {
    "preflight", "setup", "scheduled_execution", "shutdown",
    "recording_finalization",
};

uint64_t now_ns() {
  return uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(
                      std::chrono::steady_clock::now().time_since_epoch())
                      .count());
}

// The kernel thread id: the TID that perf records on Linux.
uint64_t thread_id() {
#if defined(__linux__)
  return uint64_t(syscall(SYS_gettid));
#elif defined(__APPLE__)
  uint64_t id = 0;
  pthread_threadid_np(nullptr, &id);
  return id;
#else
  return 0;
#endif
}

// A host time in an observation record: a decimal string, because it can be
// above 2^53 (docs/profile-report.md, Conventions).
std::string host_ns(uint64_t ns) { return std::to_string(ns); }

enum class Outcome { Completed, Failed, Interrupted };

const char *outcome_record_name(Outcome outcome) {
  switch (outcome) {
    case Outcome::Completed:
      return "completed";
    case Outcome::Failed:
      return "failed";
    case Outcome::Interrupted:
      break;
  }
  return "interrupted";
}

struct FailedActivation {
  uint64_t activation_index;
  uint64_t virtual_time_ns;
  uint64_t wall_ns;
  Outcome outcome;
};

// Counts and timing shared by a Task and a Replay participant's publication
// Slots: both are attempted, then completed, failed or interrupted.
struct WorkRecord {
  explicit WorkRecord(uint64_t seed) : timing(seed) {}

  uint64_t attempted = 0;
  uint64_t completed = 0;
  uint64_t failed = 0;
  uint64_t interrupted = 0;
  DurationDistribution timing;
  std::optional<FailedActivation> failed_activation;

  void record(uint64_t slot_ns, uint64_t wall_ns, Outcome outcome) {
    const uint64_t index = attempted++;
    if (outcome == Outcome::Completed) {
      completed++;
      timing.add(index, slot_ns, wall_ns);
      return;
    }
    (outcome == Outcome::Failed ? failed : interrupted)++;
    if (!failed_activation)
      failed_activation = FailedActivation{index, slot_ns, wall_ns, outcome};
  }
};

struct TaskRecord {
  std::string participant;
  std::string task;
  TaskKind kind;
  uint64_t period_ns;
  uint64_t offset_ns;
  WorkRecord work;
};

struct ReplayRecord {
  std::string participant;
  uint64_t publications = 0;
  WorkRecord work;
};

struct ParticipantRecord {
  std::string name;
  ParticipantKind kind;
  // A Process participant's reap: absent before it, null if it failed.
  std::optional<std::optional<rusage>> reaped;
};

struct Collector {
  std::optional<uint64_t> run_start_ns;
  std::optional<uint64_t> run_end_ns;
  std::optional<Phase> current_phase;
  uint64_t phase_start_ns = 0;
  std::array<std::optional<uint64_t>, size_t(Phase::kCount)> phase_ns;
  std::optional<uint64_t> last_virtual_time_ns;
  std::optional<rusage> runner_usage;
  std::vector<ParticipantRecord> participants;
  std::vector<TaskRecord> tasks;
  std::vector<ReplayRecord> replays;
  uint64_t next_seed = kBaseSeed;
  bool lost_measurement = false;
  // The Activation observation sidecar (#316), when requested.
  std::unique_ptr<ObservationLog> log;

  // A record that cannot be made is counted as dropped, never thrown.
  void observe(const json &record) noexcept {
    if (!log) return;
    try {
      log->append(record.dump(-1, ' ', false,
                              json::error_handler_t::replace) +
                  "\n");
    } catch (...) {
      log->drop();
    }
  }

  void close_phase(uint64_t at_ns) {
    if (!current_phase) return;
    std::optional<uint64_t> &total = phase_ns[size_t(*current_phase)];
    total = total.value_or(0) + (at_ns - phase_start_ns);
    if (log)
      observe({{"kind", "phase"},
               {"phase", kPhaseRecordNames[size_t(*current_phase)]},
               {"begin_ns", host_ns(phase_start_ns)},
               {"end_ns", host_ns(at_ns)}});
    current_phase.reset();
  }

  void observe_slot(uint64_t slot_ns) {
    if (!last_virtual_time_ns || slot_ns > *last_virtual_time_ns)
      last_virtual_time_ns = slot_ns;
  }
};

Collector &collector() {
  static Collector instance;
  return instance;
}

// Instrumentation must never replace or abort the Run it observes: a
// measurement that cannot be stored is reported as lost instead.
template <typename Update>
void guarded(Update update) noexcept {
  try {
    update(collector());
  } catch (...) {
    try {
      collector().lost_measurement = true;
    } catch (...) {
    }
  }
}

const char *task_kind_name(TaskKind kind) {
  return kind == TaskKind::NativeTask ? "native_task" : "process_step";
}

const char *timing_scope(TaskKind kind) {
  return kind == TaskKind::NativeTask ? "inclusive_native_activation"
                                      : "inclusive_process_step";
}

// One closed interval of a Task activation or a Replay publication Slot.
// `index` is the zero-based attempt of that Task or Replay participant.
void observe_work(Collector &c, const char *kind,
                  const std::string &participant, const std::string *task,
                  const char *task_kind, uint64_t index, uint64_t slot_ns,
                  uint64_t begin_ns, uint64_t end_ns, Outcome outcome) {
  if (!c.log) return;
  json record = {{"kind", kind},
                 {"participant", participant},
                 {"index", index},
                 {"virtual_time_ns", slot_ns},
                 {"begin_ns", host_ns(begin_ns)},
                 {"end_ns", host_ns(end_ns)},
                 {"outcome", outcome_record_name(outcome)},
                 {"tid", thread_id()}};
  if (task) {
    record["task"] = *task;
    record["task_kind"] = task_kind;
  }
  c.observe(record);
}

const char *participant_kind_name(ParticipantKind kind) {
  switch (kind) {
    case ParticipantKind::Native:
      return "native";
    case ParticipantKind::Process:
      return "process";
    case ParticipantKind::Replay:
      break;
  }
  return "replay";
}

const char *outcome_name(Outcome outcome) {
  return outcome == Outcome::Interrupted ? "interrupted" : "failed";
}

// Sets `key` to `value`, or to null with `reason` in the object's
// `unavailable` map. Every null measurement in the report carries a reason.
template <typename T>
void set_or_unavailable(json &object, const char *key,
                        const std::optional<T> &value, const char *reason) {
  if (value) {
    object[key] = *value;
  } else {
    object[key] = nullptr;
    object["unavailable"][key] = reason;
  }
}

std::optional<double> finite_ratio(double numerator, double denominator) {
  if (denominator <= 0) return std::nullopt;
  const double ratio = numerator / denominator;
  if (!std::isfinite(ratio)) return std::nullopt;
  return ratio;
}

json timing_json(const DurationDistribution &d, const char *scope) {
  json j = {{"scope", scope}, {"completed", d.count()},
            {"sum_ns", d.sum_ns()}, {"unavailable", json::object()}};
  const char *empty = "no_completed_activations";
  const bool any = d.count() > 0;
  set_or_unavailable(j, "min_ns", any ? std::optional(d.min_ns()) : std::nullopt,
                     empty);
  set_or_unavailable(j, "max_ns", any ? std::optional(d.max_ns()) : std::nullopt,
                     empty);
  set_or_unavailable(j, "mean_ns", d.mean_ns(), empty);
  set_or_unavailable(j, "stddev_ns", d.stddev_ns(), empty);
  const std::pair<const char *, Percentile> percentiles[] = {
      {"p50_ns", Percentile::P50},
      {"p95_ns", Percentile::P95},
      {"p99_ns", Percentile::P99},
  };
  for (const auto &[key, p] : percentiles) {
    const PercentileValue value = d.percentile(p);
    set_or_unavailable(j, key, value.value_ns,
                       value.unavailable_reason ? value.unavailable_reason
                                                : empty);
  }
  std::vector<uint64_t> samples = d.samples();
  std::sort(samples.begin(), samples.end());
  j["quantiles"] = {
      {"method", "nearest_rank"},
      {"approximate", d.approximate()},
      {"sample_count", d.count()},
      {"retained_count", samples.size()},
      {"reservoir",
       {{"algorithm", "algorithm_r"},
        {"generator", "splitmix64"},
        {"algorithm_version", 1},
        {"capacity", DurationDistribution::kReservoirCapacity},
        {"seed", d.seed()}}},
  };
  j["samples_ns"] = samples;
  json slowest = json::array();
  for (const SlowActivation &a : d.slowest())
    slowest.push_back({{"activation_index", a.activation_index},
                       {"virtual_time_ns", a.virtual_time_ns},
                       {"wall_ns", a.duration_ns}});
  j["slowest"] = std::move(slowest);
  return j;
}

json counts_json(const WorkRecord &work) {
  json j = {{"attempted", work.attempted},
            {"completed", work.completed},
            {"failed", work.failed},
            {"interrupted", work.interrupted},
            {"failed_activation", nullptr}};
  if (work.failed_activation)
    j["failed_activation"] = {
        {"activation_index", work.failed_activation->activation_index},
        {"virtual_time_ns", work.failed_activation->virtual_time_ns},
        {"outcome", outcome_name(work.failed_activation->outcome)}};
  return j;
}

json failed_wall_json(const WorkRecord &work) {
  if (!work.failed_activation) return nullptr;
  return {{"activation_index", work.failed_activation->activation_index},
          {"wall_ns", work.failed_activation->wall_ns}};
}

const char *const kResourceFields[] = {
    "collector",     "interval",       "includes_waited_descendants",
    "user_cpu_ns",   "system_cpu_ns",  "peak_rss_bytes",
    "peak_rss_kind",
};

// How one resource scope is measured.
struct ResourceScope {
  const char *scope;
  const char *collector;
  const char *interval;
  bool includes_waited_descendants;
  const char *peak_rss_kind;
  std::vector<const char *> limitations;
};

// One resource record; every value is null for `missing_reason` when there
// is no measurement.
json resource_json(const ResourceScope &how,
                   const std::optional<ResourceUsage> &usage,
                   const char *missing_reason) {
  json j = {{"scope", how.scope},
            {"limitations", json::array()},
            {"unavailable", json::object()}};
  if (!usage) {
    for (const char *field : kResourceFields)
      set_or_unavailable(j, field, std::optional<int>(), missing_reason);
    return j;
  }
  for (const char *limitation : how.limitations)
    j["limitations"].push_back(limitation);
  j["collector"] = how.collector;
  j["interval"] = how.interval;
  j["includes_waited_descendants"] = how.includes_waited_descendants;
  j["user_cpu_ns"] = usage->cpu.user_ns;
  j["system_cpu_ns"] = usage->cpu.system_ns;
  j["peak_rss_kind"] = how.peak_rss_kind;
  set_or_unavailable(j, "peak_rss_bytes", usage->peak_rss_bytes,
                     "not_reported_by_os");
  return j;
}

// On Linux a high-water mark survives exec: a process starts with the
// resident size its parent had when it forked.
std::vector<const char *> exec_limitations() {
#if defined(__linux__)
  return {"peak_includes_parent_rss_at_spawn"};
#else
  return {};
#endif
}

std::optional<ResourceUsage> measured(const std::optional<rusage> &usage) {
  if (!usage || !kMaxRssUnit) return std::nullopt;
  return from_rusage(*usage, *kMaxRssUnit);
}

json resources_json(const Collector &c) {
  const char *platform = kMaxRssUnit ? nullptr : "unsupported_platform";
  std::vector<std::optional<CpuTime>> cpu_scopes;

  const std::optional<ResourceUsage> runner = measured(c.runner_usage);
  cpu_scopes.push_back(runner ? std::optional(runner->cpu) : std::nullopt);
  const ResourceScope runner_scope{"runner_process", "getrusage_self",
                                   "runner_start_to_run_end", false,
                                   "process_peak_rss", exec_limitations()};
  json runner_record = resource_json(
      runner_scope, runner, platform ? platform : "not_reported_by_os");

  std::vector<const char *> process_limitations = exec_limitations();
  process_limitations.push_back("descendants_counted_only_when_waited");
  const ResourceScope process_scope{"process_participant", "wait4_child",
                                    "spawn_to_reap", true,
                                    "largest_process_peak_rss",
                                    process_limitations};
  json processes = json::array();
  for (const ParticipantRecord &p : c.participants) {
    if (p.kind != ParticipantKind::Process) continue;
    std::optional<ResourceUsage> usage;
    const char *reason = platform;
    if (!reason && !p.reaped) reason = "not_started";
    if (!reason && p.reaped && !*p.reaped) reason = "not_reported_by_os";
    if (!reason) usage = measured(**p.reaped);
    cpu_scopes.push_back(usage ? std::optional(usage->cpu) : std::nullopt);
    json record = resource_json(process_scope, usage, reason);
    record["participant"] = p.name;
    processes.push_back(std::move(record));
  }

  // The runner's self usage excludes the children it reaped, and each child
  // is reaped once, so these scopes do not overlap and their CPU adds up.
  // Their peaks do not: no memory total is reported.
  const std::optional<CpuTime> total = disjoint_cpu_total(cpu_scopes);
  json cpu_total = {{"scope", "runner_and_process_participants"},
                    {"unavailable", json::object()}};
  set_or_unavailable(cpu_total, "user_cpu_ns",
                     total ? std::optional(total->user_ns) : std::nullopt,
                     "incomplete_scopes");
  set_or_unavailable(cpu_total, "system_cpu_ns",
                     total ? std::optional(total->system_ns) : std::nullopt,
                     "incomplete_scopes");

  return {{"runner", std::move(runner_record)},
          {"process_participants", std::move(processes)},
          {"native_participants", "shared_with_runner"},
          {"cpu_total", std::move(cpu_total)}};
}

std::optional<std::string> cpu_description() {
#ifdef __APPLE__
  char brand[256];
  size_t size = sizeof brand;
  if (sysctlbyname("machdep.cpu.brand_string", brand, &size, nullptr, 0) == 0)
    return std::string(brand);
#else
  std::ifstream cpuinfo("/proc/cpuinfo");
  std::string line;
  while (std::getline(cpuinfo, line)) {
    if (line.rfind("model name", 0) != 0) continue;
    const size_t colon = line.find(':');
    if (colon == std::string::npos) continue;
    const size_t start = line.find_first_not_of(" \t", colon + 1);
    if (start != std::string::npos) return line.substr(start);
  }
#endif
  return std::nullopt;
}

json host_json() {
  json j = {{"unavailable", json::object()}};
  utsname names;
  const bool known = uname(&names) == 0;
  const char *reason = "not_reported_by_os";
  set_or_unavailable(j, "os",
                     known ? std::optional<std::string>(names.sysname)
                           : std::nullopt,
                     reason);
  set_or_unavailable(j, "os_release",
                     known ? std::optional<std::string>(names.release)
                           : std::nullopt,
                     reason);
  set_or_unavailable(j, "architecture",
                     known ? std::optional<std::string>(names.machine)
                           : std::nullopt,
                     reason);
  const unsigned cpus = std::thread::hardware_concurrency();
  set_or_unavailable(j, "logical_cpu_count",
                     cpus ? std::optional<unsigned>(cpus) : std::nullopt,
                     reason);
  set_or_unavailable(j, "cpu_description", cpu_description(), reason);
  return j;
}

std::string run_status(const RunFacts &facts) {
  if (facts.exit_code == 0) return "succeeded";
  if (facts.exit_code == 2) return "configuration_error";
  if (facts.failure_category && *facts.failure_category == "interrupted")
    return "interrupted";
  return "run_failure";
}

json execution_json(const Collector &c, const RunFacts &facts) {
  json participants = json::array();
  for (const ParticipantRecord &p : c.participants) {
    json tasks = json::array();
    for (const TaskRecord &t : c.tasks) {
      if (t.participant != p.name) continue;
      json row = {{"task", t.task},
                  {"kind", task_kind_name(t.kind)},
                  {"period_ns", t.period_ns},
                  {"offset_ns", t.offset_ns}};
      row.update(counts_json(t.work));
      tasks.push_back(std::move(row));
    }
    json row = {{"participant", p.name},
                {"kind", participant_kind_name(p.kind)},
                {"tasks", std::move(tasks)},
                {"replay", nullptr}};
    for (const ReplayRecord &r : c.replays) {
      if (r.participant != p.name) continue;
      json replay = {{"publications", r.publications}};
      replay.update(counts_json(r.work));
      row["replay"] = std::move(replay);
    }
    participants.push_back(std::move(row));
  }
  json j = {{"participants", std::move(participants)},
            {"unavailable", json::object()}};
  set_or_unavailable(j, "duration_ns", facts.duration_ns,
                     "manifest_not_loaded");
  set_or_unavailable(j, "last_virtual_time_ns", c.last_virtual_time_ns,
                     "no_slot_opened");
  return j;
}

json observational_json(const Collector &c, const RunFacts &facts) {
  json wall = {{"boundary",
                "native runner start before Manifest load through "
                "Participant cleanup and Recording close"},
               {"unavailable", json::object()}};
  std::optional<uint64_t> wall_ns;
  if (c.run_start_ns && c.run_end_ns) wall_ns = *c.run_end_ns - *c.run_start_ns;
  set_or_unavailable(wall, "wall_ns", wall_ns, "not_measured");

  json phases = {{"unavailable", json::object()}};
  uint64_t attributed = 0;
  for (size_t i = 0; i < size_t(Phase::kCount); i++) {
    const char *reason = "not_reached";
    if (Phase(i) == Phase::RecordingFinalization && !facts.recording)
      reason = "no_recording";
    set_or_unavailable(phases, kPhaseNames[i], c.phase_ns[i], reason);
    attributed += c.phase_ns[i].value_or(0);
  }
  std::optional<uint64_t> unattributed;
  if (wall_ns && *wall_ns >= attributed) unattributed = *wall_ns - attributed;
  set_or_unavailable(phases, "unattributed_ns", unattributed, "not_measured");

  json tasks = json::array();
  uint64_t native_completed = 0;
  uint64_t steps_completed = 0;
  for (const TaskRecord &t : c.tasks) {
    (t.kind == TaskKind::NativeTask ? native_completed : steps_completed) +=
        t.work.completed;
    tasks.push_back({{"participant", t.participant},
                     {"task", t.task},
                     {"kind", task_kind_name(t.kind)},
                     {"timing", timing_json(t.work.timing, timing_scope(t.kind))},
                     {"failed_activation", failed_wall_json(t.work)}});
  }
  json replays = json::array();
  for (const ReplayRecord &r : c.replays)
    replays.push_back(
        {{"participant", r.participant},
         {"timing",
          timing_json(r.work.timing, "inclusive_replay_publication_slot")},
         {"failed_activation", failed_wall_json(r.work)}});

  const std::optional<uint64_t> scheduled =
      c.phase_ns[size_t(Phase::ScheduledExecution)];
  const double scheduled_s = scheduled ? double(*scheduled) / 1e9 : 0.0;
  json throughput = {{"denominator", "scheduled_execution_ns"},
                     {"completed_native_activations", native_completed},
                     {"completed_process_steps", steps_completed},
                     {"unavailable", json::object()}};
  set_or_unavailable(throughput, "scheduled_execution_ns", scheduled,
                     "not_reached");
  set_or_unavailable(throughput, "native_activations_per_s",
                     finite_ratio(double(native_completed), scheduled_s),
                     "no_scheduled_execution");
  set_or_unavailable(throughput, "process_steps_per_s",
                     finite_ratio(double(steps_completed), scheduled_s),
                     "no_scheduled_execution");

  json speed = {{"unavailable", json::object()}};
  std::optional<double> scheduled_factor;
  std::optional<double> end_to_end_factor;
  const char *speed_reason = "run_not_successful";
  if (facts.exit_code == 0 && facts.duration_ns) {
    speed_reason = "no_scheduled_execution";
    // Virtual nanoseconds per wall nanosecond: above 1 is faster than real
    // time.
    scheduled_factor = finite_ratio(double(*facts.duration_ns),
                                    double(scheduled.value_or(0)));
    if (wall_ns)
      end_to_end_factor =
          finite_ratio(double(*facts.duration_ns), double(*wall_ns));
  }
  set_or_unavailable(speed, "scheduled_factor", scheduled_factor,
                     speed_reason);
  set_or_unavailable(speed, "end_to_end_factor", end_to_end_factor,
                     speed_reason);

  return {{"run_wall_time", std::move(wall)},
          {"phases", std::move(phases)},
          {"tasks", std::move(tasks)},
          {"replay", std::move(replays)},
          {"throughput", std::move(throughput)},
          {"virtual_time_speed", std::move(speed)},
          {"resources", resources_json(c)}};
}

json report_json(const Collector &c, const RunFacts &facts) {
  json failure = nullptr;
  if (facts.exit_code != 0) {
    failure = {{"message", facts.failure_message.value_or("")},
               {"category", facts.failure_category.value_or("run")},
               {"participant", nullptr},
               {"virtual_time_ns", nullptr}};
    if (facts.failure_participant)
      failure["participant"] = *facts.failure_participant;
    if (facts.failure_virtual_time_ns)
      failure["virtual_time_ns"] = *facts.failure_virtual_time_ns;
  }
  json reasons = json::array();
  if (facts.exit_code != 0) reasons.push_back(run_status(facts));
  json collection_errors = json::array();
  if (c.lost_measurement)
    collection_errors.push_back(
        {{"scope", "collector"},
         {"message", "a measurement could not be stored"}});

  json identity = {{"manifest_path", facts.manifest_path},
                   {"sil_version", facts.sil_version},
                   {"source_repository", facts.source_repository},
                   {"source_revision", facts.source_revision},
                   {"unavailable", json::object()}};
  set_or_unavailable(identity, "manifest_hash", facts.manifest_hash,
                     "manifest_not_loaded");

  json configuration = {
      {"measurement_mode", "diagnostics"},
      {"recording", facts.recording},
      {"provenance_mode", facts.provenance_mode},
      {"participant_timeout_ms", nullptr},
      {"held_deadline_participant", nullptr},
      {"max_protocol_line_bytes", facts.max_protocol_line_bytes},
      {"max_step_output_messages", facts.max_step_output_messages},
      {"max_step_inline_payload_bytes", facts.max_step_inline_payload_bytes},
  };
  if (facts.participant_timeout_ms)
    configuration["participant_timeout_ms"] = *facts.participant_timeout_ms;
  // A held deadline means a debugger may have stopped the Run: its wall
  // times are not performance evidence.
  if (facts.held_deadline_participant)
    configuration["held_deadline_participant"] =
        *facts.held_deadline_participant;

  json artifacts = {{"recording", nullptr},
                    {"provenance", facts.provenance_path},
                    {"failure_report", nullptr}};
  if (facts.recording) artifacts["recording"] = facts.recording_path;
  if (facts.failure_report_path)
    artifacts["failure_report"] = *facts.failure_report_path;

  return {
      {"sil_run_diagnostics", kReportVersion},
      {"collector",
       {{"name", "sil-run-diagnostics"},
        {"collector_version", kCollectorVersion},
        {"clock", "host_monotonic"},
        {"slowest_retained", DurationDistribution::kSlowestRetained},
        {"p95_minimum_samples", DurationDistribution::kP95MinimumSamples},
        {"p99_minimum_samples", DurationDistribution::kP99MinimumSamples}}},
      {"identity", std::move(identity)},
      {"host", host_json()},
      {"configuration", std::move(configuration)},
      {"run",
       {{"exit_code", facts.exit_code},
        {"status", run_status(facts)},
        {"failure", std::move(failure)}}},
      {"completeness",
       {{"run_complete", facts.exit_code == 0}, {"reasons", std::move(reasons)}}},
      {"collection_errors", std::move(collection_errors)},
      {"execution", execution_json(c, facts)},
      {"observational", observational_json(c, facts)},
      {"artifacts", std::move(artifacts)},
  };
}

std::string errno_text(int error) { return std::strerror(error); }

// Publishes `content` at `path` only if nothing is there yet: the bytes go to
// a temporary sibling first and are then linked into place, so a reader never
// sees a partial report and a prior report is never replaced.
void publish_new_file(const fs::path &path, const std::string &content) {
  std::string name = path.string() + ".tmp-XXXXXX";
  const int fd = mkostemp(name.data(), O_CLOEXEC);
  if (fd < 0)
    throw std::runtime_error("cannot create a temporary file beside '" +
                             path.string() + "': " + errno_text(errno));
  const mode_t mask = umask(0);
  umask(mask);
  fchmod(fd, 0666 & ~mask);
  size_t written = 0;
  while (written < content.size()) {
    const ssize_t n =
        ::write(fd, content.data() + written, content.size() - written);
    if (n < 0 && errno == EINTR) continue;
    if (n <= 0) {
      const int error = errno;
      ::close(fd);
      ::unlink(name.c_str());
      throw std::runtime_error("cannot write '" + name + "': " +
                               errno_text(error));
    }
    written += size_t(n);
  }
  if (::close(fd) != 0) {
    const int error = errno;
    ::unlink(name.c_str());
    throw std::runtime_error("cannot close '" + name + "': " +
                             errno_text(error));
  }
  if (::link(name.c_str(), path.c_str()) != 0) {
    const int error = errno;
    ::unlink(name.c_str());
    throw std::runtime_error("cannot publish '" + path.string() +
                             "': " + errno_text(error));
  }
  ::unlink(name.c_str());
}

}  // namespace

void start_run() noexcept {
  guarded([](Collector &c) {
    c.run_start_ns = now_ns();
    c.current_phase = Phase::Preflight;
    c.phase_start_ns = *c.run_start_ns;
  });
}

void enter_phase(Phase phase) noexcept {
  guarded([phase](Collector &c) {
    if (c.current_phase == phase) return;
    const uint64_t at = now_ns();
    c.close_phase(at);
    c.current_phase = phase;
    c.phase_start_ns = at;
  });
}

void end_run() noexcept {
  guarded([](Collector &c) {
    const uint64_t at = now_ns();
    c.close_phase(at);
    c.run_end_ns = at;
    rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) == 0) c.runner_usage = usage;
    if (c.log) c.log->close();
  });
}

bool observe_activations(const fs::path &path, uint64_t limit_bytes,
                         std::string &error) {
  const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC,
                        0666);
  if (fd < 0) {
    error = errno_text(errno);
    return false;
  }
  Collector &c = collector();
  c.log = std::make_unique<ObservationLog>(fd, limit_bytes);
  json header = {{"sil_activation_observations", 1},
                 {"clock", "host_monotonic"},
                 {"runner_pid", getpid()},
                 {"runner_tid", thread_id()},
                 {"limit_bytes", limit_bytes},
                 {"pid_namespace", nullptr}};
#ifdef __linux__
  // perf records PIDs of its own PID namespace; the reader compares this
  // identity with the collector's before it joins by PID.
  struct stat ns;
  if (::stat("/proc/self/ns/pid", &ns) == 0)
    header["pid_namespace"] = {{"device", uint64_t(ns.st_dev)},
                               {"inode", uint64_t(ns.st_ino)}};
#endif
  c.observe(header);
  return true;
}

SpawnTime::SpawnTime() noexcept : ns_(now_ns()) {}

void process_spawned(const std::string &participant, pid_t pid,
                     const SpawnTime &forked) noexcept {
  guarded([&](Collector &c) {
    c.observe({{"kind", "spawn"},
               {"participant", participant},
               {"pid", pid},
               {"at_ns", host_ns(forked.ns())}});
  });
}

void participant(const std::string &name, ParticipantKind kind) noexcept {
  guarded([&](Collector &c) { c.participants.push_back({name, kind, std::nullopt}); });
}

Id task(const std::string &participant, const std::string &task,
        TaskKind kind, uint64_t period_ns, uint64_t offset_ns) noexcept {
  Id id = 0;
  guarded([&](Collector &c) {
    c.tasks.push_back({participant, task, kind, period_ns, offset_ns,
                       WorkRecord(c.next_seed++)});
    id = c.tasks.size() - 1;
  });
  return id;
}

void process_reaped(const std::string &participant, pid_t pid,
                    const rusage *usage) noexcept {
  guarded([&](Collector &c) {
    c.observe({{"kind", "reap"},
               {"participant", participant},
               {"pid", pid},
               {"reaped", usage != nullptr},
               {"at_ns", host_ns(now_ns())}});
    for (ParticipantRecord &p : c.participants)
      if (p.name == participant)
        p.reaped = usage ? std::optional<rusage>(*usage)
                         : std::optional<rusage>();
  });
}

Id replay(const std::string &participant) noexcept {
  Id id = 0;
  guarded([&](Collector &c) {
    c.replays.push_back({participant, 0, WorkRecord(c.next_seed++)});
    id = c.replays.size() - 1;
  });
  return id;
}

void write_report(const fs::path &path, const RunFacts &facts) {
  const std::string text =
      report_json(collector(), facts)
          .dump(2, ' ', false, json::error_handler_t::replace) +
      "\n";
  publish_new_file(path, text);
}

Activation::Activation(Id task, uint64_t slot_ns) noexcept
    : task_(task), slot_ns_(slot_ns), start_ns_(now_ns()) {}

namespace {

void record_activation(Id task, uint64_t slot_ns, uint64_t start_ns,
                       uint64_t end_ns, Outcome outcome) noexcept {
  guarded([&](Collector &c) {
    c.observe_slot(slot_ns);
    TaskRecord &t = c.tasks.at(task);
    const uint64_t index = t.work.attempted;
    t.work.record(slot_ns, end_ns - start_ns, outcome);
    observe_work(c, "activation", t.participant, &t.task,
                 task_kind_name(t.kind), index, slot_ns, start_ns, end_ns,
                 outcome);
  });
}

void record_replay(Id replay, uint64_t slot_ns, uint64_t start_ns,
                   uint64_t end_ns, uint64_t published,
                   Outcome outcome) noexcept {
  guarded([&](Collector &c) {
    c.observe_slot(slot_ns);
    ReplayRecord &r = c.replays.at(replay);
    const uint64_t index = r.work.attempted;
    r.publications += published;
    r.work.record(slot_ns, end_ns - start_ns, outcome);
    observe_work(c, "replay", r.participant, nullptr, nullptr, index,
                 slot_ns, start_ns, end_ns, outcome);
  });
}

}  // namespace

void Activation::completed() noexcept {
  const uint64_t end = now_ns();
  done_ = true;
  record_activation(task_, slot_ns_, start_ns_, end, Outcome::Completed);
}

Activation::~Activation() {
  if (done_) return;
  const uint64_t end = now_ns();
  const Outcome outcome =
      run_interrupted() ? Outcome::Interrupted : Outcome::Failed;
  record_activation(task_, slot_ns_, start_ns_, end, outcome);
}

ReplayWork::ReplayWork(Id replay, const Replayer &replayer,
                       uint64_t slot_ns, const uint64_t &publications) noexcept
    : replay_(replay),
      slot_ns_(slot_ns),
      publications_(publications),
      publications_before_(publications),
      start_ns_(now_ns()),
      due_(replayer.next_publish_ns() == slot_ns) {}

void ReplayWork::completed() noexcept {
  if (!due_) return;
  const uint64_t end = now_ns();
  done_ = true;
  record_replay(replay_, slot_ns_, start_ns_, end,
                publications_ - publications_before_, Outcome::Completed);
}

ReplayWork::~ReplayWork() {
  if (!due_ || done_) return;
  const uint64_t end = now_ns();
  const Outcome outcome =
      run_interrupted() ? Outcome::Interrupted : Outcome::Failed;
  record_replay(replay_, slot_ns_, start_ns_, end,
                publications_ - publications_before_, outcome);
}

namespace {

struct LaunchWrapper {
  std::string participant;
  std::string path;
};

std::optional<LaunchWrapper> &launch_wrapper_setting() {
  static std::optional<LaunchWrapper> setting;
  return setting;
}

std::optional<std::string> &held_deadline_setting() {
  static std::optional<std::string> participant;
  return participant;
}

}  // namespace

void wrap_launch(const std::string &participant, const fs::path &wrapper) {
  launch_wrapper_setting() = LaunchWrapper{participant, wrapper.string()};
}

const std::string *launch_wrapper(const std::string &participant) noexcept {
  const auto &setting = launch_wrapper_setting();
  if (!setting || setting->participant != participant) return nullptr;
  return &setting->path;
}

void hold_deadline(const std::string &participant) {
  held_deadline_setting() = participant;
}

bool deadline_held(const std::string &participant) noexcept {
  return held_deadline_setting() == participant;
}

}  // namespace sil::diagnostics

#endif
