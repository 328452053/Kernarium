// SPDX-License-Identifier: GPL-2.0-or-later
//
// The measurement build's counters (cpu/arm64/jit/jit_measurement.hpp): the
// line sums every live executor's counters with those of the executors that
// have gone, names each counter and every number the phone gate reads, and
// reports a line that did not fit as the capacity; and the shadows of the table
// of indirect targets (cpu/arm64/jit/v2/v2_probe_shadow.hpp).

#include "cpu/arm64/jit/jit_measurement.hpp"
#include "cpu/arm64/jit/v2/v2_indirect.hpp"
#include "cpu/arm64/jit/v2/v2_probe_shadow.hpp"
#include "require.hpp"

#include <array>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <thread>
#include <fcntl.h>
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

/* The executors the registry has seen so far (the snapshot row runs first, so
 * that the reporter starts under the signal's own action). */
struct Seen final {
	unsigned live{};
	unsigned created{};
	unsigned v2_created{};
};

[[nodiscard]] Seen seen()
{
	Seen result;
	const auto text = line();
	const auto at = text.find(" live=");
	require(at != std::string::npos &&
		std::sscanf(text.c_str() + at, " live=%u created=%u v2_created=%u",
			    &result.live, &result.created, &result.v2_created) == 3,
		"the line's header could not be read");
	return result;
}

[[nodiscard]] std::string header(const char *tag, unsigned live, unsigned created,
				 unsigned v2_created)
{
	return std::string{"JITMEAS "} + tag + " wall=1234 up_ns=0 live=" +
	       std::to_string(live) + " created=" + std::to_string(created) +
	       " v2_created=" + std::to_string(v2_created) + " ";
}

void the_line_sums_live_and_retired_executors()
{
	const auto base = seen();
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
	require(has(text, header("test", base.live + 2, base.created + 2,
				 base.v2_created + 1).c_str()),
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
	require(has(text, (" live=" + std::to_string(base.live + 1) + " created=" +
			   std::to_string(base.created + 2) + " v2_created=" +
			   std::to_string(base.v2_created + 1) + " ").c_str()),
		"the live executors after one has gone");
	require(has(text, " retired_v2=12 "),
		"the gone executor's counts are kept and no more are added");
	require(has(text, " compile_ns_v2=0 compile_ns_legacy=0"),
		"the compile times close the line");
	arm64::unregister_jit_measurement(&second);
	text = line("final");
	require(has(text, "JITMEAS final ") &&
		has(text, (" live=" + std::to_string(base.live) + " created=" +
			   std::to_string(base.created + 2) + " ").c_str()),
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

void a_line_that_does_not_fit_is_the_capacity()
{
	std::array<char, 32> text{};
	const auto used = arm64::format_jit_measurement(
		text.data(), text.size(), "test", 1U, 0U);
	require(used == text.size(), "a short buffer reports its capacity");
}

/* ---- the shadows of the table of indirect targets ----------------------- */

namespace v2 = ::uml::cpu::arm64::jit::v2;

constexpr std::uint64_t first_tag = v2::indirect_tag_bits(1, 0);
constexpr std::uint64_t other_tag = v2::indirect_tag_bits(2, 0);
/* Three targets of one set of the real table (and of the table of twice the
 * entries): flipping bits 14 and 2, or 15 and 3, leaves the folded index the
 * same, and the second flip leaves its thirteenth bit, which the wide table
 * indexes with, the same too; the first flip changes that bit. */
constexpr std::uint64_t target_a = 0x7f00'1230ULL;
constexpr std::uint64_t target_same_set = target_a ^ 0x4004U;
constexpr std::uint64_t target_same_slot = target_a ^ 0x8008U;

/* The real table the dispatcher keeps, as a model: one entry per index, the
 * key it names. A training reports the key it found there. */
struct RealTable final {
	std::array<std::uint64_t, v2::indirect_entry_count> key{};
	v2::ProbeShadow shadow;

	v2::ProbeShadow::Verdict train(std::uint64_t target, std::uint64_t tag,
				       v2::UnitId owner)
	{
		const auto index = v2::indirect_index_of(target);
		const auto before = key[index];
		key[index] = target | tag;
		return shadow.miss(target, tag, owner, before);
	}
};

void the_shadows_agree_on_where_the_three_targets_collide()
{
	require(v2::indirect_index_of(target_a) ==
			v2::indirect_index_of(target_same_set) &&
		v2::indirect_index_of(target_a) ==
			v2::indirect_index_of(target_same_slot),
		"the targets share an entry of the real table");
	const auto wide = [](std::uint64_t target) {
		return ((target ^ (target >> v2::indirect_fold_shift)) >>
			v2::indirect_index_shift) &
		       (2U * v2::indirect_entry_count - 1U);
	};
	require(wide(target_a) != wide(target_same_set) &&
		wide(target_a) == wide(target_same_slot),
		"the table of twice the entries tells the first two apart only");
}

void a_second_way_and_a_wider_table_serve_what_the_real_one_lost()
{
	RealTable table;
	auto verdict = table.train(target_a, first_tag, 1);
	require(!verdict.two_way && !verdict.wide && !verdict.any &&
		!verdict.desync, "a first miss is served by nothing");
	verdict = table.train(target_same_set, first_tag, 2);
	require(!verdict.any && !verdict.desync, "the partner is new");
	/* The real table now names the partner. */
	verdict = table.train(target_a, first_tag, 1);
	require(verdict.two_way, "the second way still holds the first target");
	require(verdict.wide, "so does the table of twice the entries");
	require(verdict.any && !verdict.desync, "and the one that forgets nothing");
	require(verdict.prior_owner == 2, "the entry replaced was the partner's");
}

void three_targets_of_one_slot_displace_the_second_way_in_turn()
{
	RealTable table;
	(void)table.train(target_a, first_tag, 1);
	(void)table.train(target_same_set, first_tag, 2);
	(void)table.train(target_same_slot, first_tag, 3);
	/* The third target took the first way (the toggle began there), and a
	 * missed first target takes the second, the partner's. */
	auto verdict = table.train(target_a, first_tag, 1);
	require(!verdict.two_way, "two ways hold two of the three");
	require(!verdict.wide, "the first and third share the one slot");
	require(verdict.any && !verdict.desync, "the unbounded one holds all");
	verdict = table.train(target_same_set, first_tag, 2);
	require(!verdict.two_way, "the partner was replaced in turn");
	require(verdict.wide, "the table of twice the entries has its own slot");
	require(verdict.any && !verdict.desync, "the replica kept up");
}

void a_key_of_another_tag_serves_nothing()
{
	RealTable table;
	(void)table.train(target_a, first_tag, 1);
	const auto verdict = table.train(target_a, other_tag, 2);
	require(!verdict.two_way && !verdict.wide && !verdict.any,
		"an entry of another address space or mode is a different key");
	require(!verdict.desync && verdict.prior_owner == 1,
		"it replaced the first tag's entry");
}

void a_retirement_forgets_the_units_it_names()
{
	/* A target of another set, which no retirement here names. */
	constexpr std::uint64_t other_set = 0x7f00'2230ULL;
	RealTable table;
	(void)table.train(target_a, first_tag, 1);
	(void)table.train(other_set, first_tag, 2);
	table.shadow.retire([](v2::UnitId unit) { return unit == 1; });
	/* The dispatcher clears the real entries of the retired unit as well. */
	table.key[v2::indirect_index_of(target_a)] = 0;
	auto verdict = table.train(target_a, first_tag, 1);
	require(!verdict.two_way && !verdict.wide && !verdict.any,
		"the retired unit's target is held by no shadow");
	require(!verdict.desync, "and the replica agrees with the cleared entry");
	verdict = table.train(other_set, first_tag, 2);
	require(verdict.two_way && verdict.wide && verdict.any && !verdict.desync,
		"a unit that was not retired is still held");
}

void a_clearing_forgets_everything_and_a_wrong_report_is_a_desync()
{
	RealTable table;
	(void)table.train(target_a, first_tag, 1);
	(void)table.train(target_same_set, first_tag, 2);
	table.shadow.clear();
	table.key.fill(0);
	auto verdict = table.train(target_a, first_tag, 1);
	require(!verdict.two_way && !verdict.wide && !verdict.any &&
		!verdict.desync, "nothing is held after a clearing");
	/* A report of what the real table held that differs from the replica. */
	verdict = table.shadow.miss(target_a, first_tag, 1, other_tag | target_a);
	require(verdict.desync, "a replica that was not the real table is named");
}

/* A retirement reaches the second way of a set: the owner of the target that
 * sits there is retired, and the first way's stays. */
void a_retirement_reaches_the_second_way_of_a_set()
{
	RealTable table;
	(void)table.train(target_a, first_tag, 1);
	(void)table.train(target_same_set, first_tag, 2);
	/* Both ways of the set hold a target; the second owner is retired, and
	 * the dispatcher clears the real entry that unit owned. */
	table.shadow.retire([](v2::UnitId unit) { return unit == 2; });
	table.key[v2::indirect_index_of(target_same_set)] = 0;
	auto verdict = table.train(target_a, first_tag, 1);
	require(verdict.two_way && verdict.wide && verdict.any && !verdict.desync,
		"the first way still holds its target");
	verdict = table.train(target_same_set, first_tag, 2);
	require(!verdict.two_way && !verdict.wide && !verdict.any &&
		!verdict.desync, "the retired owner's target in the second way is gone");
}

/* ---- the snapshot on SIGINFO ---------------------------------------------- */

/* stderr, redirected to a file for the reporter's lines. */
class StderrCapture final {
public:
	StderrCapture()
		: path_{std::filesystem::temp_directory_path() /
			("uml-jitmeas-" + std::to_string(::getpid()) + ".log")}
	{
		std::fflush(stderr);
		saved_ = ::dup(2);
		const int file = ::open(path_.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
		require(saved_ >= 0 && file >= 0, "stderr could not be redirected");
		::dup2(file, 2);
		::close(file);
	}
	~StderrCapture()
	{
		std::fflush(stderr);
		::dup2(saved_, 2);
		::close(saved_);
		std::filesystem::remove(path_);
	}
	StderrCapture(const StderrCapture &) = delete;
	StderrCapture &operator=(const StderrCapture &) = delete;

	[[nodiscard]] std::size_t lines(const char *prefix) const
	{
		std::ifstream in{path_};
		std::string line;
		std::size_t count = 0;
		while (std::getline(in, line))
			count += line.rfind(prefix, 0) == 0;
		return count;
	}

private:
	std::filesystem::path path_;
	int saved_{-1};
};

/* Waits, for at most five seconds, until the reporter has written `want` lines
 * that begin with `prefix`. */
[[nodiscard]] bool wait_for_lines(const StderrCapture &capture,
				  const char *prefix, std::size_t want)
{
	const auto deadline =
		std::chrono::steady_clock::now() + std::chrono::seconds{5};
	while (capture.lines(prefix) < want) {
		if (std::chrono::steady_clock::now() >= deadline)
			return false;
		std::this_thread::sleep_for(std::chrono::milliseconds{20});
	}
	return true;
}

[[nodiscard]] bool same_action(const struct sigaction &a,
			       const struct sigaction &b)
{
	return a.sa_handler == b.sa_handler && a.sa_flags == b.sa_flags &&
	       std::memcmp(&a.sa_mask, &b.sa_mask, sizeof(a.sa_mask)) == 0;
}

volatile std::sig_atomic_t custom_handler_ran = 0;
void custom_handler(int) { custom_handler_ran = 1; }

/* A SIGINFO takes a snapshot in a first run and in a second, with two
 * executors each, and the reporter takes nothing of the signal: its action,
 * flags and mask are the same afterwards, whether the process holds the
 * default, ignores it or has a handler of its own, and that handler still
 * runs. */
void a_snapshot_is_taken_in_every_run_and_leaves_the_signal_as_it_was()
{
	enum class Disposition { dfl, ignored, custom };
	for (const auto disposition :
	     {Disposition::dfl, Disposition::ignored, Disposition::custom}) {
		struct sigaction held {};
		sigemptyset(&held.sa_mask);
		held.sa_handler = disposition == Disposition::dfl ? SIG_DFL
				  : disposition == Disposition::ignored ? SIG_IGN
									: &custom_handler;
		held.sa_flags = disposition == Disposition::custom
					? (SA_RESTART | SA_ONSTACK)
					: 0;
		struct sigaction original {};
		require(sigaction(SIGINFO, &held, &original) == 0, "sigaction");
		struct sigaction before {};
		require(sigaction(SIGINFO, nullptr, &before) == 0, "sigaction");
		custom_handler_ran = 0;
		{
			StderrCapture capture;
			for (int run = 0; run < 2; ++run) {
				arm64::JitMeasurement first{};
				arm64::JitMeasurement second{};
				arm64::register_jit_measurement(&first, true);
				arm64::register_jit_measurement(&second, true);
				require(::kill(::getpid(), SIGINFO) == 0, "kill");
				require(wait_for_lines(capture, "JITMEAS snap ",
						       static_cast<std::size_t>(run + 1)),
					"a snapshot was not taken in a run");
				arm64::unregister_jit_measurement(&first);
				arm64::unregister_jit_measurement(&second);
			}
		}
		struct sigaction after {};
		require(sigaction(SIGINFO, nullptr, &after) == 0, "sigaction");
		require(same_action(before, after),
			"the action, flags or mask of SIGINFO changed");
		if (disposition == Disposition::custom) {
			const auto deadline = std::chrono::steady_clock::now() +
					      std::chrono::seconds{5};
			while (custom_handler_ran == 0 &&
			       std::chrono::steady_clock::now() < deadline)
				std::this_thread::sleep_for(std::chrono::milliseconds{20});
			require(custom_handler_ran == 1,
				"a handler of the process's own did not run");
		}
		require(sigaction(SIGINFO, &original, nullptr) == 0, "sigaction");
	}
}

} // namespace

int main()
{
	/* First: the reporter starts at the first executor, and that start must
	 * leave the signal as it found it. */
	a_snapshot_is_taken_in_every_run_and_leaves_the_signal_as_it_was();
	the_line_sums_live_and_retired_executors();
	every_counter_is_named_in_the_line();
	a_line_that_does_not_fit_is_the_capacity();
	the_shadows_agree_on_where_the_three_targets_collide();
	a_second_way_and_a_wider_table_serve_what_the_real_one_lost();
	three_targets_of_one_slot_displace_the_second_way_in_turn();
	a_key_of_another_tag_serves_nothing();
	a_retirement_forgets_the_units_it_names();
	a_clearing_forgets_everything_and_a_wrong_report_is_a_desync();
	a_retirement_reaches_the_second_way_of_a_set();
	std::puts("jit measurement tests passed");
	return 0;
}
