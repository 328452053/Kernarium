// SPDX-License-Identifier: GPL-2.0-or-later
//
// The measurement build's counters (cpu/arm64/jit/jit_measurement.hpp): the
// line sums every live executor's counters with those of the executors that
// have gone, names each counter and every number the phone gate reads, and
// reports a line that did not fit as the capacity.

#include "cpu/arm64/jit/jit_measurement.hpp"
#include "require.hpp"

#include <array>
#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <pthread.h>
#include <string>

#if !UML_JIT_MEASUREMENT
#error "this test is built with the measurement counters on"
#endif

namespace {

namespace arm64 = ::uml::cpu::arm64;

using uml::testing::require;

std::atomic<int> sigusr1_handled{0};

void count_sigusr1(int, siginfo_t *, void *) { ++sigusr1_handled; }

[[nodiscard]] std::string line(const char *tag = "test") {
	std::array<char, 4096> text{};
	const auto used = arm64::format_jit_measurement(
		text.data(), text.size(), tag, 1234U, 0U);
	require(used > 0 && used < text.size(), "the line did not fit");
	return {text.data(), used};
}

[[nodiscard]] bool has(const std::string &text, const char *needle) {
	return text.find(needle) != std::string::npos;
}

void the_line_sums_live_and_retired_executors()
{
	arm64::JitMeasurement first{};
	arm64::JitMeasurement second{};
	first.retired_v2 = 5;
	first.v2_dispatches = 2;
	first.arena_resets = 1;
	second.retired_v2 = 7;
	second.retired_legacy = 11;
	arm64::register_jit_measurement(&first, true);
	arm64::register_jit_measurement(&second, false);
	auto text = line();
	require(has(text, "JITMEAS test wall=1234 up_ns=0 live=2 created=2 "
	                  "v2_created=1 "),
		"the line's header");
	require(has(text, " retired_v2=12 "), "the retired counts are summed");
	require(has(text, " retired_legacy=11 "), "one executor's counter");
	require(has(text, " v2_dispatches=2 "), "the other executor's counter");
	require(has(text, " arena_resets=1 "), "a reset count");
	/* An executor that has gone keeps its counts in the sum, and counts
	 * nothing after it has. */
	arm64::unregister_jit_measurement(&first);
	first.retired_v2 = 1000;
	text = line();
	require(has(text, " live=1 created=2 v2_created=1 "),
		"the live executors after one has gone");
	require(has(text, " retired_v2=12 "),
		"the gone executor's counts are kept and no more are added");
	require(has(text, " compile_ns_v2=0 compile_ns_legacy=0"),
		"the compile times close the line");
	arm64::unregister_jit_measurement(&second);
	text = line("final");
	require(has(text, "JITMEAS final ") && has(text, " live=0 created=2 "),
		"the tag and the empty registry");
	require(has(text, " retired_legacy=11 "), "both executors' counts");
}

void every_counter_is_named_in_the_line()
{
	const auto text = line();
#define UML_JIT_MEASUREMENT_NAMED(name)                                        \
	require(has(text, " " #name "="), "a counter missing from the line: " #name);
	UML_JIT_MEASUREMENT_FIELDS(UML_JIT_MEASUREMENT_NAMED)
#undef UML_JIT_MEASUREMENT_NAMED
}

/* The host's count of what the process retired closes the line, for a run
 * whose time depends on the load of the machine. */
void the_line_carries_the_instructions_the_host_counted()
{
	const auto text = line();
	require(has(text, " ru_insns=") && has(text, " ru_cycles=") &&
			has(text, " ru_user_ns=") && has(text, " ru_sys_ns="),
		"the host's counts are missing from the line");
}

/* The reporter takes no signal: the guest kernel wakes a vCPU with SIGUSR1,
 * through a handler it installs on the alternate stack and without
 * SA_RESTART, and a thread-directed SIGUSR1 must reach that handler after the
 * reporter starts as before. The handler is installed before the first
 * executor is registered (main), which is what starts the reporter, and this
 * row, the last, finds it, its flags and its delivery as they were. */
void install_a_sigusr1_handler_like_the_kernels()
{
	struct sigaction wanted{};
	wanted.sa_sigaction = &count_sigusr1;
	wanted.sa_flags = SA_SIGINFO | SA_ONSTACK;
	sigemptyset(&wanted.sa_mask);
	require(::sigaction(SIGUSR1, &wanted, nullptr) == 0, "no handler");
	require(::pthread_kill(::pthread_self(), SIGUSR1) == 0 &&
			sigusr1_handled.load() == 1,
		"the handler does not run before the reporter");
}

void the_reporter_left_the_sigusr1_handler_alone()
{
	struct sigaction now{};
	require(::sigaction(SIGUSR1, nullptr, &now) == 0, "no handler read");
	require(now.sa_sigaction == &count_sigusr1 &&
			(now.sa_flags & (SA_SIGINFO | SA_ONSTACK | SA_RESTART)) ==
				(SA_SIGINFO | SA_ONSTACK),
		"the reporter replaced the SIGUSR1 handler or its flags");
	require(::pthread_kill(::pthread_self(), SIGUSR1) == 0 &&
			sigusr1_handled.load() == 2,
		"a thread-directed SIGUSR1 missed the handler after the reporter");
}

void a_line_that_does_not_fit_is_the_capacity()
{
	std::array<char, 32> text{};
	const auto used = arm64::format_jit_measurement(
		text.data(), text.size(), "test", 1U, 0U);
	require(used == text.size(), "a short buffer reports its capacity");
}

} // namespace

int main()
{
	install_a_sigusr1_handler_like_the_kernels();
	the_line_sums_live_and_retired_executors();
	every_counter_is_named_in_the_line();
	the_line_carries_the_instructions_the_host_counted();
	a_line_that_does_not_fit_is_the_capacity();
	the_reporter_left_the_sigusr1_handler_alone();
	std::puts("jit measurement tests passed");
	return 0;
}
