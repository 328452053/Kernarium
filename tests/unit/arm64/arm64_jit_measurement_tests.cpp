// SPDX-License-Identifier: GPL-2.0-or-later
//
// The measurement build's counters (cpu/arm64/jit/jit_measurement.hpp): the
// line sums every live executor's counters with those of the executors that
// have gone, names each counter and every number the phone gate reads, and
// reports a line that did not fit as the capacity.

#include "cpu/arm64/jit/jit_measurement.hpp"
#include "require.hpp"

#include <array>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <unistd.h>

#if !UML_JIT_MEASUREMENT
#error "this test is built with the measurement counters on"
#endif

namespace {

namespace arm64 = ::uml::cpu::arm64;

using uml::testing::require;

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

/* SIGUSR1 asks for a line at once, tagged snap: a run driven in steps reads
 * the counters between them. The line goes to stderr, which this redirects to a
 * file for the wait, bounded. */
void a_signal_writes_a_snapshot_line()
{
	arm64::JitMeasurement counters{};
	counters.v2_terminals = 977;
	arm64::register_jit_measurement(&counters, true);
	std::FILE *scratch = std::tmpfile();
	require(scratch != nullptr, "no scratch file for the snapshot");
	const int file = ::fileno(scratch);
	std::fflush(stderr);
	const int saved = ::dup(2);
	require(saved >= 0 && ::dup2(file, 2) >= 0, "stderr was not redirected");
	std::raise(SIGUSR1);
	std::string written;
	const auto deadline =
		std::chrono::steady_clock::now() + std::chrono::seconds{5};
	while (std::chrono::steady_clock::now() < deadline &&
	       !has(written, " v2_terminals=977 ")) {
		std::this_thread::sleep_for(std::chrono::milliseconds{50});
		std::array<char, 8192> chunk{};
		const auto size = ::pread(file, chunk.data(), chunk.size() - 1, 0);
		written.assign(chunk.data(), size > 0 ? static_cast<std::size_t>(size) : 0U);
	}
	::dup2(saved, 2);
	::close(saved);
	std::fclose(scratch);
	arm64::unregister_jit_measurement(&counters);
	require(has(written, "JITMEAS snap ") && has(written, " v2_terminals=977 "),
		"the signal did not write a snapshot line");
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
	the_line_sums_live_and_retired_executors();
	every_counter_is_named_in_the_line();
	the_line_carries_the_instructions_the_host_counted();
	a_signal_writes_a_snapshot_line();
	a_line_that_does_not_fit_is_the_capacity();
	std::puts("jit measurement tests passed");
	return 0;
}
