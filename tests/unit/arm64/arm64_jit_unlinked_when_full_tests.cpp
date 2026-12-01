// SPDX-License-Identifier: GPL-2.0-or-later
/* What the JIT executor does when its table of link records (or of indirect
 * sites) cannot take the block it is about to store:
 *
 * - an executor of the legacy backend alone recycles the whole cache and
 *   counts the reset as the table's, whichever entry (A64, A32 or T32) ran
 *   into it;
 * - a full arena recycles the cache, whatever the tables hold.
 *
 * A program is a chain of blocks, each a few instructions and a direct (or an
 * indirect) branch to the next, so every block asks the table for a record
 * of its own and one for its target. The tables are capped through the
 * diagnostics options, which is how a test fills them. */
#include "jit_test_support.hpp"
#include "runtime_test_route.hpp"

#include "cpu/arm64/aarch32/guest_key.hpp"
#include "cpu/arm64/cpu_state.hpp"
#include "cpu/arm64/jit/jit_cache_geometry.hpp"
#include "cpu/arm64/jit/jit_executor.hpp"
#include "memory/static_guest_memory.hpp"

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <optional>
#include <span>
#include <vector>

using namespace uml::emulator::tests;

namespace {

namespace arm64 = uml::cpu::arm64;
namespace key = uml::cpu::arm64::aarch32;
using uml::cpu::EngineEvent;
using uml::cpu::JitBackend;
using arm64::JitExecutor;
using arm64::JitExecutorDiagnosticsOptions;
using arm64::JitExecutorOptions;
using uml::memory::StaticGuestMemory;

constexpr std::uint32_t code_base = 0x00f0'0000U;
/* A block holds at most five words, so the chain's blocks lie 32 bytes
 * apart and a branch to the next one is a fixed distance. */
constexpr std::uint32_t stride = 32;
constexpr std::size_t blocks = 20;

enum class Isa { a64, a32, t32 };
/* How a block leaves: a direct branch to the next block, or an indirect one
 * whose target a register advances by a stride each time. */
enum class Flavor { direct, indirect };

[[nodiscard]] const char *name(Isa isa) noexcept
{
	return isa == Isa::a64 ? "A64" : isa == Isa::a32 ? "A32" : "T32";
}

[[nodiscard]] const char *name(Flavor flavor) noexcept
{
	return flavor == Flavor::direct ? "direct" : "indirect";
}

/* The code of the chain, in a generation of its own. Every block adds one
 * to r0 (x0), and the last ends with a system call. */
class Chain final {
public:
	Chain(unsigned long generation, Isa isa, Flavor flavor)
		: generation_{generation}, isa_{isa}, flavor_{flavor}, backing_{1},
		  mapping_{generation, code_base, backing_, 1}
	{
		for (std::size_t index = 0; index < blocks; ++index)
			write_block(index, 1);
	}

	/* Block `index` with its add adding `step`, a change to guest code that
	 * the address space publishes. */
	void write_block(std::size_t index, std::uint32_t step)
	{
		const auto words = block_words(index, step);
		const auto address = std::size_t{stride} * index;
		for (std::size_t word = 0; word < words.size(); ++word) {
			if (isa_ == Isa::t32) {
				const auto half = static_cast<std::uint16_t>(words[word]);
				backing_.put(address + 2U * word,
					     std::as_bytes(std::span{&half, 1}));
			} else {
				backing_.put32(address + 4U * word, words[word]);
			}
		}
		require(darwin_uml_static_vm_invalidate_code_generation(
				generation_, code_base + address, stride) == 0);
	}

	/* The guest instructions block `index` retires on its way out. */
	[[nodiscard]] std::size_t retired(std::size_t index) const
	{
		return block_words(index, 1).size();
	}

	[[nodiscard]] arm64::CpuState task() const
	{
		arm64::CpuState cpu{};
		if (isa_ == Isa::a64) {
			cpu.pc = code_base;
			cpu.registers[5] = code_base;
			return cpu;
		}
		cpu.a32 = 1;
		if (isa_ == Isa::t32) {
			cpu.pc = key::t32_key(code_base);
			cpu.registers[5] = code_base | 1U;
		} else {
			cpu.pc = key::a32_key(code_base);
			cpu.registers[5] = code_base;
		}
		return cpu;
	}

	[[nodiscard]] Isa isa() const noexcept { return isa_; }
	[[nodiscard]] unsigned long generation() const noexcept
	{
		return generation_;
	}

private:
	/* The instructions of a block: words, or halfwords for T32. */
	[[nodiscard]] std::vector<std::uint32_t> block_words(
		std::size_t index, std::uint32_t step) const
	{
		const bool last = index + 1 == blocks;
		std::vector<std::uint32_t> words;
		switch (isa_) {
		case Isa::a64:
			/* A word v2 hands to the legacy backend, which lowers it in
			 * line, so that the block is a legacy block in an executor
			 * of the second backend as well. */
			words.push_back(0xd53b'e05fU); // mrs xzr, cntvct_el0
			words.push_back(0x9100'0000U | (step << 10)); // add x0, x0, #step
			if (last) {
				words.push_back(0xd400'0001U); // svc #0
			} else if (flavor_ == Flavor::direct) {
				words.push_back(0x1400'0006U); // b +24
			} else {
				words.push_back(0x9100'80a5U); // add x5, x5, #32
				words.push_back(0xd61f'00a0U); // br x5
			}
			break;
		case Isa::a32:
			words.push_back(0xe280'0000U | step); // add r0, r0, #step
			if (last) {
				words.push_back(0xef00'0000U); // svc #0
			} else if (flavor_ == Flavor::direct) {
				words.push_back(0xea00'0005U); // b +20
			} else {
				words.push_back(0xe285'5020U); // add r5, r5, #32
				words.push_back(0xe12f'ff15U); // bx r5
			}
			break;
		case Isa::t32:
			words.push_back(0x3000U | step); // adds r0, #step
			if (last) {
				words.push_back(0xdf00U); // svc #0
			} else if (flavor_ == Flavor::direct) {
				words.push_back(0xe00dU); // b +26
			} else {
				words.push_back(0x3520U); // adds r5, #32
				words.push_back(0x4728U); // bx r5
			}
			break;
		}
		return words;
	}

	unsigned long generation_;
	Isa isa_;
	Flavor flavor_;
	JitBacking backing_;
	JitMapping mapping_;
};

[[nodiscard]] JitExecutor make_executor(JitBackend backend,
	std::optional<std::size_t> direct_links,
	std::optional<std::size_t> indirect_links = std::nullopt,
	std::size_t arena = 0)
{
	return JitExecutor{
		JitExecutorOptions{.jit_backend = backend},
		JitExecutorDiagnosticsOptions{
			.code_arena_size = arena,
			.direct_link_capacity = direct_links,
			.indirect_link_capacity = indirect_links,
		}};
}

/* The entries one pass takes: how many guest instructions each retired. */
struct Pass final {
	std::vector<std::size_t> entries;
	EngineEvent event{};
};

/* One entry into `executor`, through the A64 or the AArch32 block entry the
 * chain's ISA selects. */
[[nodiscard]] std::size_t enter(JitExecutor &executor,
	StaticGuestMemory &memory, const Chain &chain, arm64::CpuState &cpu,
	EngineEvent &event)
{
	require(executor.begin_execution(chain.generation(), cpu.pc));
	std::size_t executed = 0;
	event = chain.isa() == Isa::a64 ?
		executor.run_block(cpu, memory, chain.generation(), executed) :
		executor.run_a32_block(cpu, memory, chain.generation(), executed);
	executor.end_execution();
	return executed;
}

/* The chain from its first block to its system call; `added` is what r0 (x0)
 * holds at the end. */
[[nodiscard]] Pass run_pass(JitExecutor &executor, StaticGuestMemory &memory,
	const Chain &chain, std::uint64_t added = blocks)
{
	Pass pass;
	auto cpu = chain.task();
	for (std::size_t entry = 0; entry < 4U * blocks; ++entry) {
		const auto executed = enter(executor, memory, chain, cpu, pass.event);
		pass.entries.push_back(executed);
		if (pass.event == EngineEvent::system_call) {
			require(cpu.registers[0] == added,
				"the chain computed another value");
			return pass;
		}
		require(pass.event == EngineEvent::continued);
	}
	require(false, "a chain did not reach its system call");
	return pass;
}

/* A legacy executor recycles the cache when a table is full, and counts the
 * reset as the table's, in the entry of every ISA. */
void a_legacy_executor_counts_the_resets_its_tables_cause(
	Isa isa, Flavor flavor, unsigned long generation)
{
	const Chain chain{generation, isa, flavor};
	/* Eight records hold the first blocks of a direct chain (each asks for
	 * its own and its target's); three sites hold the first of an indirect
	 * one. */
	auto executor = flavor == Flavor::direct ?
		make_executor(JitBackend::legacy, 8) :
		make_executor(JitBackend::legacy, std::nullopt, 3);
	StaticGuestMemory memory;
	const auto pass = run_pass(executor, memory, chain);
	require(pass.event == EngineEvent::system_call);
	const auto cache = executor.cache_validation_diagnostics();
	require(cache.link_table_resets >= 1,
		"the table's recycling of the cache was not counted");
	require(cache.arena_resets == 0,
		"the arena was reset, which only the table's full state caused");
	require((flavor == Flavor::direct) == (cache.indirect_link_refusals == 0),
		"the refused indirect sites were not counted as the chain has them");
	std::printf("legacy executor counts the %s table's resets in %s (%llu)\n",
		name(flavor), name(isa),
		static_cast<unsigned long long>(cache.link_table_resets));
}

} // namespace

int main()
{
	const uml::testing::RuntimeTestRoute runtime_route;
	require(arm64::set_jit_cache_budget(256U * 1024U * 1024U, 2));
	require(jit_available() == 1);
	unsigned long generation = 0x30b3'4000UL;
	for (const auto isa : {Isa::a64, Isa::a32, Isa::t32})
		for (const auto flavor : {Flavor::direct, Flavor::indirect})
			a_legacy_executor_counts_the_resets_its_tables_cause(
				isa, flavor, generation++);
	return 0;
}
