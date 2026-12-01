// SPDX-License-Identifier: GPL-2.0-or-later
//
// The reporter of the JIT measurement build (jit_measurement.hpp).

#include "jit_measurement.hpp"

#if UML_JIT_MEASUREMENT

#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <mach/mach_time.h>
#include <mutex>
#include <thread>
#include <vector>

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

/* A SIGINFO asks the reporter for a line at once, tagged "snap", so that a run
 * can read the counters at the edges of the phase it measures. The handler
 * only raises the flag; the reporter's thread writes the line. (Not SIGUSR1:
 * the guest kernel's CPUs wake each other with it.) */
volatile std::sig_atomic_t snapshot_requested = 0;

void request_snapshot(int) noexcept { snapshot_requested = 1; }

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
  /* SA_RESTART: the signal must not fail a system call of the emulator. */
  struct sigaction action {};
  action.sa_handler = &request_snapshot;
  sigemptyset(&action.sa_mask);
  action.sa_flags = SA_RESTART;
  sigaction(SIGINFO, &action, nullptr);
  std::thread{[] {
    using namespace std::chrono;
    auto next_tick = steady_clock::now() + seconds{10};
    for (;;) {
      std::this_thread::sleep_for(milliseconds{50});
      if (snapshot_requested != 0) {
        snapshot_requested = 0;
        report("snap");
      }
      if (steady_clock::now() >= next_tick) {
        next_tick += seconds{10};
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
  return used;
}

} // namespace uml::cpu::arm64

#endif
