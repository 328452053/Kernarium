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
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <poll.h>
#include <string>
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

/* A compile that hands a word over counts it by the class of that word: the
 * words v2 lowers to cover the gap are the ones the classes name. */
void a_handed_over_word_is_counted_by_its_class()
{
	using Class = arm64::V2DeclineClass;
	struct Row final {
		std::uint32_t word;
		Class expected;
	};
	constexpr std::array<Row, 20> rows{{
		{0xd400'0001U, Class::svc},     /* svc #0 */
		{0xd41f'ffe1U, Class::svc},     /* svc #0xffff */
		{0xd420'0000U, Class::brk},     /* brk #0 */
		{0xd43f'ffe0U, Class::brk},     /* brk #0xffff */
		{0x1ac0'4000U, Class::crc32},   /* crc32b w0, w0, w0 */
		{0x9ac3'4c41U, Class::crc32},   /* crc32x w1, w2, x3 */
		{0xd50b'7520U, Class::ic_ivau}, /* ic ivau, x0 */
		{0xd50b'753fU, Class::ic_ivau}, /* ic ivau, xzr */
		{0x1901'0440U, Class::mops},    /* cpyfp [x0]!, [x1]!, x2! */
		{0x1941'0440U, Class::mops},    /* cpyfm */
		{0x1981'0440U, Class::mops},    /* cpyfe */
		{0x19c1'0440U, Class::mops},    /* setp [x0]!, x2!, x1 */
		{0xd53b'4200U, Class::nzcv},    /* mrs x0, nzcv */
		{0xd51b'421fU, Class::nzcv},    /* msr nzcv, xzr */
		{0xd50b'7b20U, Class::dc_clean}, /* dc cvau, x0 */
		{0xd50b'7a21U, Class::dc_clean}, /* dc cvac, x1 */
		{0xd50b'7e3fU, Class::dc_clean}, /* dc civac, xzr */
		{0xd50b'7420U, Class::other},   /* dc zva, x0 */
		{0xd400'0002U, Class::other},   /* hvc */
		{0xd503'3f5fU, Class::other},   /* clrex */
	}};
	for (const auto &row : rows)
		require(arm64::classify_v2_decline(row.word) == row.expected,
			"a word is classed as the word it is");
	arm64::JitMeasurement counters{};
	for (const auto &row : rows)
		arm64::count_v2_decline(counters, row.word);
	require(counters.v2_decline_svc == 2 && counters.v2_decline_brk == 2 &&
			counters.v2_decline_crc32 == 2 &&
			counters.v2_decline_ic_ivau == 2 &&
			counters.v2_decline_mops == 4 && counters.v2_decline_nzcv == 2 &&
			counters.v2_decline_dc_clean == 3 && counters.v2_decline_other == 3,
		"each class counts its own words");
	require(counters.legacy_dispatches == 0,
		"a decline is not a dispatch");
}

#if __has_include(<libproc.h>)
/* The line carries what the whole process has retired, so a run's host
 * instructions per guest instruction need no profiler. */
void the_line_carries_the_process_instruction_count()
{
	const auto text = line();
	const auto at = text.find(" ru_insns=");
	require(at != std::string::npos, "the retired host instructions");
	require(has(text, " ru_cycles="), "the host cycles");
	require(std::strtoull(text.c_str() + at + 10, nullptr, 10) > 0,
		"this process has retired instructions");
}
#endif

/* SIGUSR1 asks for a line of its own: its tag is "snap", and it comes within
 * a poll or two, written by the reporter thread (stderr is a pipe here). */
void a_signal_asks_for_a_snapshot_line()
{
	arm64::JitMeasurement counters{};
	arm64::register_jit_measurement(&counters, true);
	std::fflush(stderr);
	const int saved = dup(STDERR_FILENO);
	int pipes[2]{-1, -1};
	require(saved >= 0 && pipe(pipes) == 0, "a pipe for the reporter");
	require(dup2(pipes[1], STDERR_FILENO) >= 0, "stderr is the pipe");
	require(std::raise(SIGUSR1) == 0, "the request is raised");
	std::string seen;
	const auto deadline =
		std::chrono::steady_clock::now() + std::chrono::seconds{5};
	const auto complete = [&seen] {
		const auto at = seen.find("JITMEAS snap ");
		return at != std::string::npos &&
		       seen.find('\n', at) != std::string::npos;
	};
	while (!complete() && std::chrono::steady_clock::now() < deadline) {
		pollfd wait{pipes[0], POLLIN, 0};
		if (poll(&wait, 1, 100) <= 0)
			continue;
		char chunk[1024];
		const auto got = read(pipes[0], chunk, sizeof chunk);
		if (got > 0)
			seen.append(chunk, static_cast<std::size_t>(got));
	}
	dup2(saved, STDERR_FILENO);
	close(saved);
	close(pipes[0]);
	close(pipes[1]);
	arm64::unregister_jit_measurement(&counters);
	require(has(seen, "JITMEAS snap "), "a signal asks for a snapshot line");
	require(has(seen, " live=1 "), "the snapshot sums the live executors");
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
	a_handed_over_word_is_counted_by_its_class();
#if __has_include(<libproc.h>)
	the_line_carries_the_process_instruction_count();
#endif
	a_signal_asks_for_a_snapshot_line();
	a_line_that_does_not_fit_is_the_capacity();
	std::puts("jit measurement tests passed");
	return 0;
}
