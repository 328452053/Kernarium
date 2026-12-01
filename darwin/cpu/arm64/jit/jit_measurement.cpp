// SPDX-License-Identifier: GPL-2.0-or-later
//
// The reporter of the JIT measurement build (jit_measurement.hpp).

#include "jit_measurement.hpp"

#if UML_JIT_MEASUREMENT

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <mach/mach_time.h>
#include <mutex>
#include <sys/event.h>
#include <thread>
#include <unistd.h>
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
  /* A SIGINFO asks the reporter for a line at once, tagged "snap", so that a
   * run can read the counters at the edges of the phase it measures. The
   * reporter's thread watches the signal on a kqueue: nothing of the host's
   * or of the guest kernel's handling of SIGINFO (its action, flags and mask,
   * which a run's signal scope restores at its end) is taken or changed, and no
   * thread ever runs a handler for it. (Not SIGUSR1: the guest kernel's CPUs
   * wake each other with it.) The queue is made here, so that a signal sent
   * after the first executor exists is never missed. */
  int queue = kqueue();
  if (queue >= 0) {
    struct kevent change;
    EV_SET(&change, SIGINFO, EVFILT_SIGNAL, EV_ADD | EV_ENABLE | EV_CLEAR, 0, 0,
           nullptr);
    if (kevent(queue, &change, 1, nullptr, 0, nullptr) != 0) {
      close(queue);
      queue = -1;
    }
  }
  std::thread{[queue] {
    using namespace std::chrono;
    auto next_tick = steady_clock::now() + seconds{10};
    for (;;) {
      const auto now = steady_clock::now();
      const auto left = next_tick > now ? next_tick - now : steady_clock::duration{};
      bool snapshot = false;
      if (queue >= 0) {
        timespec limit{};
        const auto nanos = duration_cast<std::chrono::nanoseconds>(left).count();
        limit.tv_sec = static_cast<time_t>(nanos / 1'000'000'000);
        limit.tv_nsec = static_cast<long>(nanos % 1'000'000'000);
        struct kevent event;
        const auto got = kevent(queue, nullptr, 0, &event, 1, &limit);
        snapshot = got > 0 && event.filter == EVFILT_SIGNAL;
        /* A queue that fails other than by a signal must not spin. */
        if (got < 0 && errno != EINTR)
          std::this_thread::sleep_for(milliseconds{50});
      } else {
        std::this_thread::sleep_for(left);
      }
      if (snapshot)
        report("snap");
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
