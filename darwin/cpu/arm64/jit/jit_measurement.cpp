// SPDX-License-Identifier: GPL-2.0-or-later
//
// The reporter of the JIT measurement build (jit_measurement.hpp).

#include "jit_measurement.hpp"

#if UML_JIT_MEASUREMENT

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <mach/mach_time.h>
#include <mutex>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

/* What the process retired on the host comes from proc_pid_rusage, which the
 * iOS SDKs do not publish: libproc.h exists on macOS only, and a phone
 * measurement reports its line without these four counts. */
#if __has_include(<libproc.h>)
#include <libproc.h>
#include <sys/resource.h>
#define UML_JIT_MEASUREMENT_RUSAGE 1
#else
#define UML_JIT_MEASUREMENT_RUSAGE 0
#endif

namespace uml::cpu::arm64 {
namespace {

struct Registry final {
  std::mutex mutex;
  std::vector<const JitMeasurement *> live;
  JitMeasurement retired{};
  unsigned created{};
  unsigned v2_created{};
  bool started{};
};

/* A file named by UML_JIT_MEASUREMENT_TRIGGER asks for a line of its own (tag
 * "snap") at once, so that a run that is driven in steps reads the counters
 * between them: the reporter removes the file when it writes the line. No
 * signal asks, because the guest kernel and the host own every one. */
[[nodiscard]] bool snapshot_requested(const std::string &trigger) {
  return !trigger.empty() && ::unlink(trigger.c_str()) == 0;
}

/* Never destroyed: the thread and the exit hook outlive static destruction. */
Registry &registry() {
  static auto *const instance = new Registry;
  return *instance;
}

void add(JitMeasurement &sum, const JitMeasurement &part) {
#define UML_JIT_MEASUREMENT_ADD(name) sum.name += part.name;
  UML_JIT_MEASUREMENT_FIELDS(UML_JIT_MEASUREMENT_ADD)
#undef UML_JIT_MEASUREMENT_ADD
}

[[nodiscard]] std::uint64_t nanoseconds(std::uint64_t ticks) noexcept {
  mach_timebase_info_data_t base{};
  mach_timebase_info(&base);
  return static_cast<std::uint64_t>(static_cast<double>(ticks) * base.numer /
                                    base.denom);
}

void report(const char *tag) {
  char line[4096];
  const auto used = format_jit_measurement(
      line, sizeof line, tag, static_cast<std::uint64_t>(std::time(nullptr)),
      jit_measurement_ticks());
  if (used < sizeof line)
    std::fprintf(stderr, "%s\n", line);
  std::fflush(stderr);
}

} // namespace

std::uint64_t jit_measurement_ticks() noexcept { return mach_absolute_time(); }

void register_jit_measurement(const JitMeasurement *counters, bool v2) {
  auto &state = registry();
  std::lock_guard lock{state.mutex};
  state.live.push_back(counters);
  ++state.created;
  state.v2_created += v2;
  if (state.started)
    return;
  state.started = true;
  std::atexit([] { report("final"); });
  /* Read here, before the thread: the environment is not changed behind it. */
  const char *const named = std::getenv("UML_JIT_MEASUREMENT_TRIGGER");
  std::thread{[trigger = std::string{named != nullptr ? named : ""}] {
    constexpr unsigned ticks_per_line = 100;
    unsigned ticks = 0;
    for (;;) {
      std::this_thread::sleep_for(std::chrono::milliseconds{100});
      if (snapshot_requested(trigger))
        report("snap");
      if (++ticks == ticks_per_line) {
        ticks = 0;
        report("tick");
      }
    }
  }}.detach();
}

void unregister_jit_measurement(const JitMeasurement *counters) {
  auto &state = registry();
  std::lock_guard lock{state.mutex};
  std::erase(state.live, counters);
  add(state.retired, *counters);
}

std::size_t format_jit_measurement(char *out, std::size_t capacity,
                                   const char *tag, std::uint64_t wall_seconds,
                                   std::uint64_t uptime_ticks) {
  auto &state = registry();
  JitMeasurement sum{};
  unsigned live = 0, created = 0, v2_created = 0;
  {
    std::lock_guard lock{state.mutex};
    sum = state.retired;
    for (const auto *part : state.live)
      add(sum, *part);
    live = static_cast<unsigned>(state.live.size());
    created = state.created;
    v2_created = state.v2_created;
  }
  std::size_t used = 0;
  const auto append = [&](const char *format, auto... values) {
    if (used >= capacity)
      return;
    const auto wrote = std::snprintf(out + used, capacity - used, format,
                                     values...);
    used = wrote < 0 ? capacity
                     : std::min(capacity, used + static_cast<std::size_t>(wrote));
  };
  append("JITMEAS %s wall=%llu up_ns=%llu live=%u created=%u v2_created=%u", tag,
         static_cast<unsigned long long>(wall_seconds),
         static_cast<unsigned long long>(nanoseconds(uptime_ticks)), live,
         created, v2_created);
#define UML_JIT_MEASUREMENT_PRINT(name)                                        \
  append(" %s=%llu", #name, static_cast<unsigned long long>(sum.name));
  UML_JIT_MEASUREMENT_FIELDS(UML_JIT_MEASUREMENT_PRINT)
#undef UML_JIT_MEASUREMENT_PRINT
  append(" compile_ns_v2=%llu compile_ns_legacy=%llu",
         static_cast<unsigned long long>(nanoseconds(sum.compile_ticks_v2)),
         static_cast<unsigned long long>(nanoseconds(sum.compile_ticks_legacy)));
  /* What the whole process retired on the host, which does not depend on the
   * load of the machine that ran it: the instructions and cycles its threads
   * counted, and its user and system time. */
#if UML_JIT_MEASUREMENT_RUSAGE
  rusage_info_v4 usage{};
  if (proc_pid_rusage(getpid(), RUSAGE_INFO_V4,
                      reinterpret_cast<rusage_info_t *>(&usage)) == 0)
    append(" ru_insns=%llu ru_cycles=%llu ru_user_ns=%llu ru_sys_ns=%llu",
           static_cast<unsigned long long>(usage.ri_instructions),
           static_cast<unsigned long long>(usage.ri_cycles),
           static_cast<unsigned long long>(nanoseconds(usage.ri_user_time)),
           static_cast<unsigned long long>(nanoseconds(usage.ri_system_time)));
#endif
  return used;
}

} // namespace uml::cpu::arm64

#endif
