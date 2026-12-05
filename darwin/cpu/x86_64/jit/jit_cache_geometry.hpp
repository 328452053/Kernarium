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

#include <cstddef>
#include <mutex>
#include <optional>

namespace uml::cpu::x86_64::jit {

/* The granule an iOS device serves executable memory in: the host page
 * (jit_memory::host_page_bytes). */
inline constexpr std::size_t executable_granule_bytes = 16U * 1024U;

/* The most vCPUs, and so engines, a budget is divided among: the guest
 * kernel's CONFIG_NR_CPUS. */
inline constexpr unsigned maximum_executors = 64;

/* The address-space contexts one vCPU's engine keeps translations for: the
 * most it holds at once, and the fewest a budget too small for the most is
 * divided into. An engine that needs one more releases the least recently
 * used. */
inline constexpr std::size_t maximum_spaces_per_executor = 4;
inline constexpr std::size_t minimum_spaces_per_executor = 2;

/* The bytes of one context's code buffer, a multiple of the granule: the
 * least that is worth a context and the most a buffer takes however large the
 * budget (FEXCore reaches every block of a buffer with a direct branch). The
 * derivation prefers the most spaces whose buffers are each at least
 * preferred_code_buffer_bytes. */
inline constexpr std::size_t minimum_code_buffer_bytes = 512U * 1024U;
inline constexpr std::size_t preferred_code_buffer_bytes = 2U * 1024U * 1024U;
inline constexpr std::size_t maximum_code_buffer_bytes = 32U * 1024U * 1024U;

/* What a context holds beside its code buffer, charged to the budget: the
 * dispatcher FEXCore emits for it (executable, whole granules), its software
 * TLB (FEXCore::Core::EMBEDDER_TLB_BITS entries, all dirty), the resident part
 * of its call-return stack and its lookup cache's first level. */
inline constexpr std::size_t dispatcher_bytes = 32U * 1024U;
inline constexpr std::size_t software_tlb_bytes = 512U * 1024U;
inline constexpr std::size_t call_return_resident_bytes = 32U * 1024U;
inline constexpr std::size_t lookup_entry_bytes = 16;

/* The first level of the lookup cache holds a power of two entries, from
 * FEXCore's smallest to a cap, and is sized from the code buffer: about one
 * entry for every code_bytes_per_lookup_entry bytes of it. The cap is what the
 * largest buffer asks for, so it never binds (a static_assert in
 * jit_cache_geometry.cpp ties the two). */
inline constexpr std::size_t minimum_lookup_l1_entries = 8U * 1024U;
inline constexpr std::size_t maximum_lookup_l1_entries = 128U * 1024U;
inline constexpr std::size_t code_bytes_per_lookup_entry = 256;

/* The metadata FEXCore keeps for the translations of a buffer (the block
 * list and links) is charged as 1 / this much of the buffer. */
inline constexpr std::size_t code_metadata_divisor = 8;

/* The guest pages a context holds code for are counted in its address space's
 * registry (cpu/x86_64/code_page_registry.hpp). The registry's fixed storage,
 * its membership bits and counts, is charged to every context; its entries
 * and the context's own set of the pages it counted are charged for the most
 * pages a context may count, one for every code_bytes_per_tracked_page of its
 * code buffer, each at tracked_page_entry_bytes. A context that counts more
 * drops everything it translated at the next dispatch, and so does one whose
 * buffer started over, so the entries do not outlive the translations
 * (fex_engine.hpp, FexEngine::code_page_storage). */
inline constexpr std::size_t code_page_registry_bytes = 288U * 1024U;
inline constexpr std::size_t code_bytes_per_tracked_page = 512;
inline constexpr std::size_t tracked_page_entry_bytes = 128;

/* The most pages a context with a code buffer of `buffer_bytes` counts. */
[[nodiscard]] constexpr std::size_t maximum_tracked_pages_for(
	std::size_t buffer_bytes) noexcept
{
	return buffer_bytes / code_bytes_per_tracked_page;
}

/* The most one vCPU's engine takes whatever the budget: the arm64 JIT's
 * private cap, which the launch may lower (--jit-executor-cache-budget=). */
inline constexpr std::size_t default_cache_budget_per_executor =
	256U * 1024U * 1024U;

/* The sizes one budget gives every engine. */
struct JitCacheGeometry final {
	unsigned executors{};
	std::size_t spaces_per_executor{};
	std::size_t code_buffer_bytes{};
	std::size_t lookup_l1_entries{};

	[[nodiscard]] bool operator==(const JitCacheGeometry &) const noexcept =
		default;
	[[nodiscard]] bool valid() const noexcept;

	/* The executable memory one context keeps: its code buffer and its
	 * dispatcher, each in whole granules. */
	[[nodiscard]] std::size_t executable_bytes_per_space() const noexcept;
	/* Every byte one context holds, executable or not, that the budget is
	 * charged for. */
	[[nodiscard]] std::size_t retained_bytes_per_space() const noexcept;
	/* The region the process must prepare: every context of every engine. */
	[[nodiscard]] std::size_t executable_bytes() const noexcept;
	/* What the geometry charges the budget: at most the budget it was
	 * derived from. */
	[[nodiscard]] std::size_t total_bytes() const noexcept;
};

/* The first-level lookup cache's entries for a code buffer of `buffer_bytes`. */
[[nodiscard]] std::size_t lookup_l1_entries_for(std::size_t buffer_bytes) noexcept;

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
