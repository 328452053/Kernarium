// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include "arm64_jit_v2_rows.hpp"
#include "cpu/engine_factory.hpp"

namespace v2_rows {

/* The gadget engine's run of `cpu` to its first exit. `memory` is the one this
 * engine ran with before, as the runtime's ThreadExecutionState pairs one
 * engine with one StaticGuestMemory: the gadget executor prepares a memory
 * only when the address space or its mappings change, so a fresh one at a
 * later entry into the same address space fetches from none. */
[[nodiscard]] inline uml::cpu::ExecutionResult run_gadget_reference(
	uml::cpu::CpuEngine &engine, StaticGuestMemory &memory,
	const Machine &machine, arm64::CpuState &cpu)
{
	uml::cpu::ExecutionRequest request{
		.cpu = cpu,
		.memory = memory,
		.translated_memory = &memory,
		.generation = machine.generation(),
		.instruction_budget = std::size_t{1} << 24,
	};
	return engine.run(request);
}

} // namespace v2_rows
