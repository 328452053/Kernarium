// SPDX-License-Identifier: GPL-2.0-or-later
/* The x86-64 JIT with a translated unit larger than a megabyte. A run of 300
 * `ENTER 0, 31` is one guest block, and each of its 62 accesses has its own
 * lookup in line and its own cold path, so the host code is a few megabytes.
 * The unit's cold paths lie further from the code that uses them than a
 * short address reaches, and the unit lands in the code buffer after another
 * block, at an offset that is not a page: the addresses its cold paths return
 * to must still be the ones in the unit. A host that fixes the code buffer's
 * size may also give a unit less room than it needs, and the guest block
 * then runs as shorter ones with the same result. Every case ends in the
 * stack and registers that a model of ENTER leaves. */
#include "cpu/execution_types.hpp"
#include "cpu/x86_64/cpu_state.hpp"
#include "cpu/x86_64/jit/fex_engine.hpp"
#include "platform/apple/host_features.hpp"

#include "jit_flat_memory.hpp"

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

namespace {

namespace x86_64 = uml::cpu::x86_64;

constexpr std::uint64_t code_base = 0x10000;
constexpr std::uint64_t preamble = 0x10000;
constexpr std::uint64_t unit = 0x11000;
constexpr std::uint64_t stack_base = 0x200000;
constexpr std::size_t stack_size = 0x40000;
constexpr std::uint64_t stack_top = stack_base + 0x3f000;
constexpr unsigned enters = 300;

int failures;

void expect(bool condition, const char *what)
{
	if (condition)
		return;
	std::printf("FAIL %s\n", what);
	++failures;
}

/* What `enters` of ENTER 0, 31 leave in a stack that starts as `bytes`. */
struct Model {
	std::vector<std::uint8_t> bytes;
	std::uint64_t rsp{stack_top};
	std::uint64_t rbp{stack_top};

	void push(std::uint64_t value)
	{
		rsp -= 8;
		std::memcpy(&bytes[rsp - stack_base], &value, 8);
	}

	[[nodiscard]] std::uint64_t load(std::uint64_t address) const
	{
		std::uint64_t value;
		std::memcpy(&value, &bytes[address - stack_base], 8);
		return value;
	}

	void enter_31()
	{
		push(rbp);
		const auto frame = rsp;
		for (int level = 1; level < 31; ++level) {
			rbp -= 8;
			push(load(rbp));
		}
		push(frame);
		rbp = frame;
	}
};

struct Outcome {
	bool ended_in_the_system_call{};
	std::uint64_t rax{};
	std::uint64_t rsp{};
	std::uint64_t rbp{};
	bool stack_matches{};
	std::uint64_t splits{};
};

Outcome run_case(const x86_64::jit::FexEngineOptions &options,
	bool after_the_preamble = true)
{
	uml::testing::FlatMemory memory;
	auto *code = memory.add_region(code_base, 0x4000, true);
	auto *stack = memory.add_region(stack_base, stack_size, false);
	Model model;
	model.bytes.resize(stack_size);
	for (std::size_t index = 0; index < stack_size; ++index)
		model.bytes[index] = static_cast<std::uint8_t>(index * 7 + (index >> 8) + 3);
	std::memcpy(stack, model.bytes.data(), stack_size);
	for (unsigned count = 0; count < enters; ++count)
		model.enter_31();

	/* The preamble is a small block: mov eax, 1; jmp unit. */
	const std::uint8_t first[] = {0xb8, 1, 0, 0, 0, 0xe9};
	std::memcpy(code + (preamble - code_base), first, sizeof first);
	const std::int32_t displacement = static_cast<std::int32_t>(
		unit - (preamble + sizeof first + 4));
	std::memcpy(code + (preamble - code_base) + sizeof first, &displacement, 4);
	std::size_t offset = unit - code_base;
	for (unsigned count = 0; count < enters; ++count) {
		code[offset++] = std::byte{0xc8};
		code[offset++] = std::byte{0x00};
		code[offset++] = std::byte{0x00};
		code[offset++] = std::byte{0x1f};
	}
	code[offset++] = std::byte{0x0f};
	code[offset++] = std::byte{0x05};

	x86_64::jit::FexEngine engine{
		uml::platform::apple::probed_host_capabilities(), options};
	constexpr unsigned long generation = 1;
	std::uint64_t seen_mapping = 0;
	std::uint64_t seen_code = 0;
	if (!engine.consumed_sequences(generation, x86_64::ExecutionMode::long64,
		seen_mapping, seen_code))
		engine.apply_changes(generation, x86_64::ExecutionMode::long64,
			{.mapping_sequence = 1, .code_sequence = 1}, false);
	uml::cpu::InterruptToken interrupt{};
	x86_64::CpuState cpu{};
	cpu.rip = after_the_preamble ? preamble : unit;
	cpu.rflags = 0x202;
	cpu.gpr(x86_64::Register::rsp) = stack_top;
	cpu.gpr(x86_64::Register::rbp) = stack_top;
	const auto result = engine.run(cpu, memory, {
		.generation = generation,
		.instruction_budget = 1000,
		.execution_context = nullptr,
		.interrupt = &interrupt,
		.orders_stores = false,
	});
	Outcome outcome;
	outcome.ended_in_the_system_call =
		result.execution.reason == uml::cpu::ExitReason::system_call;
	outcome.rax = cpu.gpr(x86_64::Register::rax);
	if (!after_the_preamble)
		outcome.rax = 1;
	outcome.rsp = cpu.gpr(x86_64::Register::rsp);
	outcome.rbp = cpu.gpr(x86_64::Register::rbp);
	outcome.splits = engine.code_buffer_splits();
	outcome.stack_matches =
		std::memcmp(stack, model.bytes.data(), stack_size) == 0 &&
		outcome.rsp == model.rsp && outcome.rbp == model.rbp;
	return outcome;
}

/* `splits` says whether the unit had to be compiled from fewer instructions,
 * 1 for yes, 0 for no, and -1 when the engine's own buffer decides. */
void check(const char *label, const x86_64::jit::FexEngineOptions &options,
	bool after_the_preamble, int splits)
{
	const auto outcome = run_case(options, after_the_preamble);
	expect(outcome.ended_in_the_system_call, label);
	expect(outcome.rax == 1, label);
	expect(outcome.stack_matches, label);
	expect(splits < 0 || (outcome.splits != 0) == (splits != 0), label);
}

} // namespace

int main(int argc, char **argv)
{
	/* One case, by number, when the arguments name it; every case otherwise. */
	const int only = argc == 2 ? std::atoi(argv[1]) : 0;
	if (only == 0 || only == 1)
		/* The engine's own code buffer. */
		check("the unit runs in the engine's code buffers", {}, true, -1);
	if (only == 0 || only == 2)
		/* A fixed buffer with room for it. */
		check("the unit runs in a fixed buffer with room for it",
			{.code_buffer_bytes = 8U * 1024U * 1024U}, true, 0);
	if (only == 0 || only == 3)
		/* A fixed buffer far smaller than the unit. */
		check("the unit runs as shorter ones in a fixed buffer too small for it",
			{.code_buffer_bytes = 256U * 1024U}, true, 1);
	if (only == 4)
		/* The unit first in the buffer starts on a page. */
		check("the unit runs first in a fixed buffer with room for it",
			{.code_buffer_bytes = 8U * 1024U * 1024U}, false, 0);
	if (failures != 0)
		return 1;
	std::puts("x86-64 JIT large unit tests passed");
	return 0;
}
