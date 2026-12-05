// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

/* How much memory the x86-64 JIT may keep on an iOS device and how it divides
 * it, where one blessed executable region is a fixed budget and every FEXCore
 * structure must fit the process's cache budget (runtime/guest_memory_budget.hpp,
 * x86_jit_cache_budget). The budget is one whole-process figure; each vCPU's
 * engine takes an equal share, which holds at most
 * `spaces_per_executor` address-space contexts, each with a code buffer of a
 * fixed size that starts over in place when it fills, a software TLB, a
 * lookup cache of a bounded first level and the metadata of its translations.
 * Every figure the derivation takes is a named limit below, and the engine
 * enforces each one (fex_engine.hpp: FexEngineOptions).
 *
 * Only a process with the region route (jit_memory::debugger_route()) takes
 * its engines' sizes from here; the macOS engine keeps FEXCore's own. */

#include "cpu/jit_memory/x86_cache_layout.hpp"

#include <cstddef>
#include <mutex>
#include <optional>

namespace uml::cpu::x86_64::jit {

/* The geometry of the whole-process budget `total_bytes` over `executors`
 * engines, each taking at most `per_executor_bytes`: invalid where the budget
 * leaves an engine too little for the fewest spaces of the least buffers. A
 * pure function of its arguments, bounded by the executable-region
 * ceiling. */
[[nodiscard]] JitCacheGeometry derive_jit_cache_geometry(
	std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* What a finished preparation committed: the region the process wired and
 * the budget it was wired for, as one value that never changes. */
struct JitCommittedBudget final {
	std::size_t region_bytes{};
	std::size_t total_bytes{};
	unsigned executors{};
	std::size_t per_executor_bytes{};
	JitCacheGeometry geometry;
};

/* The budget a process publishes and commits, and the engines admitted under
 * it. The process has one (the functions below); a test makes its own.
 *
 * A budget is published once, first valid pair first, and every later one is
 * checked against it. It is committed once the region that serves it exists:
 * the region's bytes are recorded with it, and only a committed budget has a
 * geometry the engines take their sizes from, is ready, or admits an engine,
 * so no reader sees a budget without the region or a region without its
 * budget. Only a process with the region route keeps any of this: without it
 * every call succeeds, nothing is kept and every engine is admitted. */
class JitCacheRegistry final {
public:
	explicit JitCacheRegistry(bool region_route) noexcept :
		region_route_{region_route}
	{
	}

	/* Publishes the whole-process budget `total_bytes` over `executors`
	 * engines, each taking at most `per_executor_bytes`, if none was
	 * published: an identical repeat succeeds and a different pair, or an
	 * invalid one, fails. */
	[[nodiscard]] bool publish(std::size_t total_bytes, unsigned executors,
		std::size_t per_executor_bytes) noexcept;

	/* Whether publish would succeed, without publishing. */
	[[nodiscard]] bool publishable(std::size_t total_bytes, unsigned executors,
		std::size_t per_executor_bytes) const noexcept;

	/* Commits the pair with the `region_bytes` that serve it: false for a pair
	 * other than the published one or the committed one, and for a region
	 * smaller than the pair's geometry needs. Publishes the pair if none was.
	 * An identical repeat succeeds and changes nothing. */
	[[nodiscard]] bool commit(std::size_t region_bytes, std::size_t total_bytes,
		unsigned executors, std::size_t per_executor_bytes) noexcept;

	[[nodiscard]] std::optional<JitCommittedBudget> committed() const noexcept;

	/* An engine is admitted before it makes its first context and gives its
	 * place back when it ends: at most the committed budget's executors at
	 * once, none before a budget is committed. */
	[[nodiscard]] bool acquire() noexcept;
	void release() noexcept;

private:
	bool region_route_;
	mutable std::mutex mutex_;
	bool published_{};
	std::size_t total_bytes_{};
	unsigned executors_{};
	std::size_t per_executor_bytes_{};
	JitCacheGeometry geometry_{};
	bool committed_{};
	std::size_t region_bytes_{};
	unsigned live_executors_{};
};

/* The process's registry (jit_memory::debugger_route() decides whether it
 * keeps anything). */
[[nodiscard]] JitCacheRegistry &process_jit_cache_registry() noexcept;

/* Publishes one whole-process budget, once, and checks every later one
 * against it: the first valid pair wins, an identical repeat succeeds and a
 * different one fails, so a region prepared for one budget never serves
 * another. Before any engine exists. A process without the region route has
 * no geometry to keep: it publishes nothing and always succeeds, and its
 * engines keep FEXCore's own sizes. An invalid pair fails and publishes
 * nothing. The engines' sizes and their admission wait for the commit
 * (jit_memory_preparation.hpp), not for this. */
[[nodiscard]] bool set_jit_cache_budget(std::size_t total_bytes,
	unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* Whether set_jit_cache_budget would succeed with the pair, without
 * publishing it. */
[[nodiscard]] bool jit_cache_budget_publishable(std::size_t total_bytes,
	unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept;

/* The geometry of the committed budget, if one was committed. */
[[nodiscard]] std::optional<JitCacheGeometry> published_jit_cache_geometry() noexcept;

/* An engine is admitted before it makes its first context, and gives its
 * place back when it ends. Where a budget is committed at most its executors
 * are admitted at once, the region's capacity; none is admitted before.
 * A process without the region route admits every engine. */
[[nodiscard]] bool acquire_jit_executor() noexcept;
void release_jit_executor() noexcept;

} // namespace uml::cpu::x86_64::jit
