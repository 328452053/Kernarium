// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

/* Preparing the executable memory the x86-64 JIT needs on an iOS device,
 * where a debugger the user attached blesses one region once per process
 * (cpu/jit_memory/executable_memory.hpp), sized from the budget the JIT will
 * run with (jit_cache_geometry.hpp). The same shapes as the arm64 JIT's
 * preparation, which the runtime asks through the same calls. */

#include "cpu/jit_memory_status.hpp"
#include "jit_cache_geometry.hpp"

#include <atomic>
#include <cstddef>

namespace uml::cpu::x86_64::jit {

using ::uml::cpu::JitMemoryStatus;

/* Prepares the region the whole-process budget `total_bytes` over `executors`
 * needs (every context of every engine, jit_cache_geometry.hpp) and publishes
 * the budget as the process's, so a run that sets the same pair finds both
 * ready. A host without the region route answers unsupported and publishes
 * nothing. Blocks for the seconds the debugger takes: call it from a worker
 * thread, before any engine exists. */
[[nodiscard]] JitMemoryStatus prepare_jit_memory(std::size_t total_bytes,
	unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* The decision behind jit_memory_prepared_for, apart from where its inputs
 * come from: a region of `prepared_bytes` serves a budget whose region needs
 * `needed_bytes` (zero for an invalid budget) when it holds them and the
 * budget may be published. */
[[nodiscard]] constexpr bool jit_prepared_region_serves(
	std::size_t prepared_bytes, std::size_t needed_bytes,
	bool publishable) noexcept
{
	return prepared_bytes != 0 && needed_bytes != 0 &&
		needed_bytes <= prepared_bytes && publishable;
}

/* Whether prepare_jit_memory with the same arguments would answer ready
 * without asking a debugger: a preparation has finished, its region holds the
 * bytes the budget needs, and the budget is the one it published. It changes
 * nothing and takes no lock, so any thread may ask as often as it likes;
 * while a preparation is under way it answers no. */
[[nodiscard]] bool jit_memory_prepared_for(std::size_t total_bytes,
	unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* The region's bytes a budget needs, zero for an invalid budget. */
[[nodiscard]] std::size_t jit_memory_region_bytes(std::size_t total_bytes,
	unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* Whether an engine may be made now: the executable memory is ready and, on
 * the region route, the budget its engines take their sizes from is
 * published too. Asked at every use, because on an iOS device both appear
 * when a debugger prepares the region, not before. */
[[nodiscard]] bool jit_memory_ready() noexcept;

/* What a finished preparation holds, as one value that never changes: the
 * region's bytes and the budget published with it. It is published once,
 * when both are in place, so a reader that sees it sees them together. */
class JitPreparedSnapshot final {
public:
	constexpr JitPreparedSnapshot() noexcept = default;

	/* Publishes the value if none was published; a later call is ignored. */
	void publish(std::size_t region_bytes, std::size_t total_bytes,
		unsigned executors, std::size_t per_executor_bytes) noexcept;

	/* Whether the published region holds what the budget needs and the budget
	 * is the published one; false before anything is published. No lock. */
	[[nodiscard]] bool serves(std::size_t total_bytes, unsigned executors,
		std::size_t per_executor_bytes =
			default_cache_budget_per_executor) const noexcept;

private:
	struct Value final {
		std::size_t region_bytes{};
		std::size_t total_bytes{};
		unsigned executors{};
		std::size_t per_executor_bytes{};
	};

	std::atomic_flag claimed_{};
	Value value_{};
	std::atomic<bool> published_{false};
};

} // namespace uml::cpu::x86_64::jit
