// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * The probe of the v2 backend's table of indirect targets
 * (v2_indirect.hpp) as a run sees it: which entry a target maps to, and that
 * the unit's probe and the dispatcher's trainer agree on it. Each row runs
 * the same script on the legacy backend and on v2, and states what v2's own
 * counters say about the run.
 */
#include "arm64_jit_v2_rows.hpp"

#include "cpu/arm64/jit/v2/v2_indirect.hpp"

#include <algorithm>
#include <csignal>
#include <initializer_list>
#include <memory>
#include <unistd.h>

namespace {

using namespace v2_rows;
namespace v2 = uml::cpu::arm64::jit::v2;

[[nodiscard]] constexpr std::uint32_t add_x0(unsigned immediate) noexcept
{
	return 0x9100'0000U | (immediate << 10U) | 0U;
}

[[nodiscard]] constexpr std::uint32_t branch_register(unsigned rn) noexcept
{
	return 0xd61f'0000U | (rn << 5U);
}

/* A guest address of the code pages. */
[[nodiscard]] constexpr std::uint64_t at(std::uint64_t offset) noexcept
{
	return code_base + offset;
}

/* The words of a program at byte offsets of the code pages. */
struct Image final {
	std::vector<std::uint32_t> words;

	void put(std::uint64_t offset, std::initializer_list<std::uint32_t> list)
	{
		const auto first = static_cast<std::size_t>(offset / 4U);
		if (words.size() < first + list.size())
			words.resize(first + list.size());
		std::copy(list.begin(), list.end(),
			  words.begin() + static_cast<std::ptrdiff_t>(first));
	}
};

[[nodiscard]] JitExecutor make_with(JitBackend backend)
{
	return JitExecutor{JitExecutorOptions{.jit_backend = backend}, {}};
}

/* What a script step returned. */
struct Step final {
	Event event{};
	std::size_t executed{};
	std::uint64_t x0{};
	std::uint64_t pc{};
	std::uint64_t dispatches{};
	V2Counts counts;
	arm64::CpuState cpu{};
};

/* One run of a program from the state `cpu`, as the engine's loop runs it. */
[[nodiscard]] Step step(JitExecutor &executor, const Machine &machine,
			arm64::CpuState &cpu, std::size_t blocks = 64)
{
	const auto result = run(executor, machine, cpu, blocks);
	Step out;
	out.event = result.event;
	out.executed = result.executed;
	out.x0 = cpu.registers[0];
	out.pc = cpu.pc;
	out.dispatches = result.v2_counts.dispatches;
	out.counts = result.v2_counts;
	out.cpu = cpu;
	return out;
}

void require_same_step(const Step &legacy, const Step &v2_step)
{
	require(v2_step.event == legacy.event);
	require(v2_step.executed == legacy.executed);
	require(v2_step.x0 == legacy.x0);
	require(v2_step.pc == legacy.pc);
}

/* The entry of a target as the rows' model computes it, written out here
 * rather than taken from the table, so that a change of the function is a
 * change of this row too. */
[[nodiscard]] constexpr std::size_t model_index(std::uint64_t target) noexcept
{
	return ((target ^ (target >> 12U)) >> 2U) & 0xfffU;
}

/* The index folds bits 25:14 of a target into bits 13:2: two targets a
 * multiple of 16 KiB apart, which shared an entry when only bits 13:2 chose
 * it, do not, and a target 4 KiB apart never did. The oracle is the formula
 * itself, spelled out, so that a change to the constants is seen here. */
void the_index_folds_the_bits_above_the_span_of_the_entry()
{
	for (std::uint64_t target = at(0x1000); target < at(0x10'0000);
	     target += 0x1004) {
		require(v2::IndirectTable::index_of(target) == model_index(target));
		require(v2::indirect_index_of(target) == model_index(target));
		require(model_index(target) < v2::indirect_entry_count);
		/* One page and 16 KiB apart: distinct entries. */
		require(model_index(target) != model_index(target + 0x1000));
		require(model_index(target) != model_index(target ^ 0x4000));
		/* The partner that shares the entry: bit 14 and bit 2 both flipped
		 * leave the xor of the two fields as it was. */
		require(model_index(target) == model_index(target ^ 0x4004));
		/* A key's own bits above 47 never move the index of the low
		 * 48. */
		require(v2::IndirectTable::index_of(target) ==
			v2::IndirectTable::index_of(target & 0xffff'ffff'ffffULL));
	}
}

/* A function at `target` that adds `immediate` to x0 and enters the system
 * call that ends the run. */
void put_function(Image &image, std::uint64_t target, unsigned immediate)
{
	image.put(target - code_base, {add_x0(immediate), svc});
}

/* The program: `br x1`, the target set by the script's step. */
[[nodiscard]] arm64::CpuState jump_to(std::uint64_t target)
{
	arm64::CpuState cpu{};
	cpu.pc = code_base;
	cpu.registers[1] = target;
	return cpu;
}

struct Pair final {
	std::uint64_t first;
	std::uint64_t second;
};

/* Both targets are trained by their first run and entered from the table by
 * the second, whichever order they are run in. The legacy backend's results
 * are the reference. */
void run_pair_twice(Pair pair, unsigned first_add, unsigned second_add,
		    bool both_stay_trained)
{
	Image image;
	image.put(0, {branch_register(1)});
	put_function(image, pair.first, first_add);
	put_function(image, pair.second, second_add);
	const std::uint64_t order[4] = {pair.first, pair.second, pair.first,
					pair.second};
	Step script[2][4];
	for (const auto backend : {JitBackend::legacy, JitBackend::v2}) {
		Machine machine{next_generation++, image.words, data_pages, true, 8};
		auto executor = make_with(backend);
		const auto index = backend == JitBackend::v2 ? 1 : 0;
		for (int run_index = 0; run_index < 4; ++run_index) {
			auto cpu = jump_to(order[run_index]);
			script[index][run_index] = step(executor, machine, cpu);
		}
	}
	for (int index = 0; index < 4; ++index)
		require_same_step(script[0][index], script[1][index]);
	require(script[1][0].x0 == first_add && script[1][1].x0 == second_add);
	/* The first two runs missed, and each trained its target. */
	require(script[1][0].counts.indirect_misses == 1 &&
		script[1][0].counts.indirect_trains == 1);
	require(script[1][1].counts.indirect_misses == 1 &&
		script[1][1].counts.indirect_trains == 1);
	for (int run_index = 2; run_index < 4; ++run_index) {
		const auto &again = script[1][run_index];
		if (both_stay_trained) {
			require(again.counts.indirect_misses == 0 &&
				again.counts.indirect_trains == 0);
			require(again.dispatches == 1);
		} else {
			/* The partner's training displaced the entry: a miss, which
			 * the dispatcher answers with the right unit. */
			require(again.counts.indirect_misses == 1 &&
				again.counts.indirect_trains == 1);
		}
	}
}

/* Targets a page apart, and 16 KiB apart (which the index of bits 13:2
 * alone made one entry), stay trained together. */
void two_targets_a_page_and_sixteen_kib_apart_stay_trained()
{
	const auto first = at(0x1000);
	run_pair_twice({first, first + 0x1000}, 1, 2, true);
	run_pair_twice({first, first + 0x4000}, 1, 2, true);
	run_pair_twice({first + 8, first + 0x4000 + 8}, 4, 8, true);
	require(model_index(first) != model_index(first + 0x4000));
}

/* Two targets that the fold still maps to one entry are a miss each time the
 * other has been trained, never a wrong jump: each run enters its own
 * function. */
void a_fold_collision_is_a_miss_and_never_a_wrong_jump()
{
	const auto first = at(0x1000);
	const auto partner = first ^ 0x4004;
	require(model_index(first) == model_index(partner) && first != partner);
	run_pair_twice({first, partner}, 1, 2, false);
}

/* The unit's probe and the dispatcher's trainer use one index: over many
 * targets, each of which maps wherever the fold sends it (to an entry of its
 * own, or to one of another that was trained after it), the second pass hits
 * exactly the targets whose entry still holds them, as a model of a direct
 * mapped table with the same index says. A probe that indexed another way
 * would miss the entry its target was trained in. The targets are 16 KiB
 * apart in groups (which the index of bits 13:2 alone made one entry) and six
 * of them have a partner the fold still maps to their entry. */
void the_probe_and_the_trainer_agree_on_every_entry()
{
	std::vector<std::uint64_t> target;
	for (unsigned group = 0; group < 12; ++group) {
		const auto base = at(0x1000 + 0x88U * group);
		for (const unsigned step_16k : group < 6 ? std::array{0U, 2U, 3U}
							 : std::array{0U, 1U, 2U})
			target.push_back(base + 0x4000U * step_16k);
		if (group < 6)
			target.push_back(base ^ 0x4004U);
	}
	Image image;
	image.put(0, {branch_register(1)});
	for (const auto each : target)
		put_function(image, each, 1);
	/* The model: the target each entry holds, which a miss trains. */
	std::array<std::size_t, v2::indirect_entry_count> holder{};
	holder.fill(target.size());
	for (std::size_t item = 0; item < target.size(); ++item)
		holder[model_index(target[item])] = item;
	std::vector<bool> expect_hit(target.size());
	std::size_t expected_misses = 0;
	for (std::size_t item = 0; item < target.size(); ++item) {
		auto &entry = holder[model_index(target[item])];
		expect_hit[item] = entry == item;
		expected_misses += expect_hit[item] ? 0U : 1U;
		entry = item;
	}
	/* The twelve targets of the six pairs that the fold does not separate
	 * miss at the second pass, each displacing its partner; the other thirty
	 * hit. */
	require(expected_misses == 12);
	Machine machine{next_generation++, image.words, data_pages, true, 16};
	auto executor = make_with(JitBackend::v2);
	for (const auto each : target) {
		auto cpu = jump_to(each);
		const auto result = step(executor, machine, cpu);
		require(result.x0 == 1 && result.counts.indirect_trains == 1);
	}
	std::size_t misses = 0;
	for (std::size_t item = 0; item < target.size(); ++item) {
		auto cpu = jump_to(target[item]);
		const auto result = step(executor, machine, cpu);
		require(result.x0 == 1);
		misses += result.counts.indirect_misses;
		require(result.counts.indirect_misses == (expect_hit[item] ? 0U : 1U));
		require(result.counts.indirect_trains == (expect_hit[item] ? 0U : 1U));
	}
	require(misses == expected_misses);
}

} // namespace

int main(int argc, char **argv)
{
	const uml::testing::RuntimeTestRoute runtime_route;
	require(arm64::set_jit_cache_budget(256U * 1024U * 1024U, 2));
	require(jit_available() == 1);
	if (argc > 1)
		only_row = argv[1];
	std::signal(SIGABRT, &report_row);
	ROW(the_index_folds_the_bits_above_the_span_of_the_entry);
	ROW(two_targets_a_page_and_sixteen_kib_apart_stay_trained);
	ROW(a_fold_collision_is_a_miss_and_never_a_wrong_jump);
	ROW(the_probe_and_the_trainer_agree_on_every_entry);
	if (rows_run == 0) {
		std::fprintf(stderr, "no row matches \"%s\"\n", only_row);
		return 1;
	}
	return 0;
}
