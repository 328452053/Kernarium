// SPDX-License-Identifier: GPL-2.0-or-later
/* The check after an instruction that may change the floating-point mode.
 * The translation of a space knows the mode it was made for (DAZ, FTZ, the
 * unmasked SIMD and x87 exceptions, RFLAGS.AC), and LDMXCSR ends the dispatch
 * only when the mode it leaves is another one. Loading the mode the space
 * already has must not end it, for every mode, including those whose bits
 * are no single run (DAZ with an unmasked invalid operation, say) and so
 * cannot be the immediate of the instruction that compares them. */
#include "cpu/execution_types.hpp"
#include "cpu/x86_64/cpu_state.hpp"
#include "cpu/x86_64/jit/fex_engine.hpp"
#include "platform/apple/host_features.hpp"
#include "jit_flat_memory.hpp"

#include <cstdint>
#include <cstdio>
#include <cstring>

int main()
{
	namespace x86 = uml::cpu::x86_64;
	const auto &host = uml::platform::apple::probed_host_capabilities();
	if (!x86::jit::fex_engine_available(host)) {
		std::puts("SKIP the x86-64 JIT cannot run on this host");
		return 0;
	}

	constexpr std::uint64_t code_base = 0x400000;
	constexpr std::uint64_t operand = 0x500000;
	constexpr std::uint32_t denormals_are_zero = 1U << 6;
	constexpr std::uint32_t flush_to_zero = 1U << 15;
	constexpr std::uint32_t invalid_operation_masked = 1U << 7;
	constexpr std::uint32_t precision_masked = 1U << 12;
	constexpr std::uint16_t x87_invalid_operation_masked = 1U << 0;
	constexpr std::uint64_t alignment_check = 1ULL << 18;

	uml::testing::FlatMemory memory;
	std::byte *const code = memory.add_region(code_base, 4096, true);
	std::byte *const data = memory.add_region(operand, 4096, false);
	// LDMXCSR [0x500000] (the operand), MOV EAX, 1, SYSCALL.
	const std::uint8_t body[] = {0x0f, 0xae, 0x14, 0x25, 0x00, 0x00, 0x50, 0x00,
		0xb8, 0x01, 0x00, 0x00, 0x00, 0x0f, 0x05};
	std::memcpy(code, body, sizeof body);
	x86::jit::FexEngine engine{host};
	engine.apply_changes(1, x86::ExecutionMode::long64,
		{.mapping_sequence = 1, .code_sequence = 1}, false);

	unsigned checked = 0;
	unsigned failures = 0;
	for (unsigned combination = 0; combination != 48; ++combination) {
		const bool daz = (combination & 1U) != 0;
		const bool ftz = (combination & 2U) != 0;
		// No unmasked exception, an invalid operation, or a precision.
		const unsigned unmasked = (combination >> 2) % 3;
		const bool x87 = ((combination >> 2) / 3 & 1U) != 0;
		const bool alignment = ((combination >> 2) / 6 & 1U) != 0;
		if (combination == 0)
			continue; // the mode of no check at all
		std::uint32_t mxcsr = 0x1f80;
		if (daz)
			mxcsr |= denormals_are_zero;
		if (ftz)
			mxcsr |= flush_to_zero;
		if (unmasked == 1)
			mxcsr &= ~invalid_operation_masked;
		if (unmasked == 2)
			mxcsr &= ~precision_masked;
		std::memcpy(data, &mxcsr, sizeof mxcsr);

		x86::CpuState state{};
		state.rip = code_base;
		state.rflags = 0x202 | (alignment ? alignment_check : 0);
		state.mxcsr = mxcsr;
		state.x87_control = x87 ? static_cast<std::uint16_t>(
			0x037f & ~x87_invalid_operation_masked) : 0x037f;
		uml::cpu::InterruptToken interrupt{};
		const auto result = engine.run(state, memory, {
			.generation = 1,
			.instruction_budget = 1000,
			.execution_context = nullptr,
			.interrupt = &interrupt,
			.orders_stores = false,
		});
		++checked;
		if (result.execution.reason != uml::cpu::ExitReason::system_call ||
		    result.execution.retired_instructions != 3 ||
		    state.gpr(x86::Register::rax) != 1) {
			std::printf("FAIL LDMXCSR of the space's own mode %#x (x87 %d, "
				    "AC %d) ended the dispatch: reason %d, retired %llu, "
				    "fault %#llx\n",
				mxcsr, x87, alignment,
				static_cast<int>(result.execution.reason),
				static_cast<unsigned long long>(
					result.execution.retired_instructions),
				static_cast<unsigned long long>(
					result.execution.fault.address));
			++failures;
		}
	}
	std::printf("floating-point mode guest checks: %u, failures: %u\n", checked,
		failures);
	return failures == 0 && checked != 0 ? 0 : 1;
}
