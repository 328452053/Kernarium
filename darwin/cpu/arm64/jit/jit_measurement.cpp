// SPDX-License-Identifier: GPL-2.0-or-later
//
// The reporter of the JIT measurement build (jit_measurement.hpp).

#include "jit_measurement.hpp"

#if UML_JIT_MEASUREMENT

#include "cpu/arm64/detail/memory_copy_set.hpp"

#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <mach/mach_time.h>
#include <mutex>
#include <thread>
#include <unistd.h>
#include <vector>

/* The process's retired instructions and cycles come from proc_pid_rusage,
 * which the iOS SDK does not publish (libproc.h is macOS only). */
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

/* SIGUSR1 asks for a line of its own (tag "snap"), written by the thread
 * below: the difference of two snaps is the counters of what ran between. */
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
  char line[2048];
  const auto used = format_jit_measurement(
      line, sizeof line, tag, static_cast<std::uint64_t>(std::time(nullptr)),
      jit_measurement_ticks());
  if (used < sizeof line)
    std::fprintf(stderr, "%s\n", line);
  std::fflush(stderr);
}

} // namespace

std::uint64_t jit_measurement_ticks() noexcept { return mach_absolute_time(); }

V2DeclineClass classify_v2_decline(std::uint32_t word) noexcept {
  if ((word & 0xffe0'001fU) == 0xd400'0001U)
    return V2DeclineClass::svc;
  if ((word & 0xffe0'001fU) == 0xd420'0000U)
    return V2DeclineClass::brk;
  if ((word & 0x7fe0'e000U) == 0x1ac0'4000U)
    return V2DeclineClass::crc32;
  if ((word & 0xffff'ffe0U) == 0xd50b'7520U)
    return V2DeclineClass::ic_ivau;
  if (arm64::detail::decode_mops(word).recognized)
    return V2DeclineClass::mops;
  if ((word & 0xffdf'ffe0U) == 0xd51b'4200U)
    return V2DeclineClass::nzcv;
  if ((word & 0xffff'ffe0U) == 0xd50b'7a20U ||
      (word & 0xffff'ffe0U) == 0xd50b'7b20U ||
      (word & 0xffff'ffe0U) == 0xd50b'7e20U)
    return V2DeclineClass::dc_clean;
  return V2DeclineClass::other;
}

void count_v2_decline(JitMeasurement &counters, std::uint32_t word) noexcept {
  switch (classify_v2_decline(word)) {
  case V2DeclineClass::svc:
    ++counters.v2_decline_svc;
    return;
  case V2DeclineClass::brk:
    ++counters.v2_decline_brk;
    return;
  case V2DeclineClass::crc32:
    ++counters.v2_decline_crc32;
    return;
  case V2DeclineClass::ic_ivau:
    ++counters.v2_decline_ic_ivau;
    return;
  case V2DeclineClass::mops:
    ++counters.v2_decline_mops;
    return;
  case V2DeclineClass::nzcv:
    ++counters.v2_decline_nzcv;
    return;
  case V2DeclineClass::dc_clean:
    ++counters.v2_decline_dc_clean;
    return;
  case V2DeclineClass::other:
    break;
  }
  ++counters.v2_decline_other;
}

void register_jit_measurement(const JitMeasurement *counters, bool v2) {
  auto &state = registry();
  std::lock_guard lock{state.mutex};
  state.live.push_back(counters);
  ++state.created;
  state.v2_created += v2;
  if (state.started)
    return;
  state.started = true;
  std::signal(SIGUSR1, request_snapshot);
  std::atexit([] { report("final"); });
  std::thread{[] {
    /* The tick every ten seconds, and a snap within 50 ms of a request. */
    unsigned polls = 0;
    for (;;) {
      std::this_thread::sleep_for(std::chrono::milliseconds{50});
      if (snapshot_requested != 0) {
        snapshot_requested = 0;
        report("snap");
      }
      if (++polls == 200) {
        polls = 0;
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
#if UML_JIT_MEASUREMENT_RUSAGE
  /* What the whole process has retired: host instructions per guest
   * instruction do not depend on the host's load. */
  rusage_info_v4 usage{};
  if (proc_pid_rusage(getpid(), RUSAGE_INFO_V4,
                      reinterpret_cast<rusage_info_t *>(&usage)) == 0)
    append(" ru_insns=%llu ru_cycles=%llu",
           static_cast<unsigned long long>(usage.ri_instructions),
           static_cast<unsigned long long>(usage.ri_cycles));
#endif
  return used;
}

} // namespace uml::cpu::arm64

#endif
