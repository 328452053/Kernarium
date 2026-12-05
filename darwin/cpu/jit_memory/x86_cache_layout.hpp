// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

/* The x86-64 executable-region layout and its cache charges, shared by the
 * engine and launch memory planning without linking the engine. */
#include "executable_memory.hpp"

#include <algorithm>
#include <bit>
#include <cstddef>

namespace uml::cpu::x86_64::jit {

/* The granule an iOS device serves executable memory in: the host page
 * (jit_memory::host_page_bytes). */
inline constexpr std::size_t executable_granule_bytes = jit_memory::host_page_bytes;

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
 * largest buffer asks for, so it never binds. */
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
	[[nodiscard]] constexpr bool valid() const noexcept;

	/* The executable memory one context keeps: its code buffer and its
	 * dispatcher, each in whole granules. */
	[[nodiscard]] constexpr std::size_t executable_bytes_per_space() const noexcept;
	/* Every byte one context holds, executable or not, that the budget is
	 * charged for. */
	[[nodiscard]] constexpr std::size_t retained_bytes_per_space() const noexcept;
	/* The region the process must prepare: every context of every engine. */
	[[nodiscard]] constexpr std::size_t executable_bytes() const noexcept;
	/* What the geometry charges the budget: at most the budget it was
	 * derived from. */
	[[nodiscard]] constexpr std::size_t total_bytes() const noexcept;
};

static_assert(dispatcher_bytes % executable_granule_bytes == 0);
static_assert(minimum_code_buffer_bytes % executable_granule_bytes == 0 &&
	preferred_code_buffer_bytes % executable_granule_bytes == 0 &&
	maximum_code_buffer_bytes % executable_granule_bytes == 0);
static_assert(minimum_code_buffer_bytes <= preferred_code_buffer_bytes &&
	preferred_code_buffer_bytes <= maximum_code_buffer_bytes);
static_assert(minimum_spaces_per_executor >= 1 &&
	minimum_spaces_per_executor <= maximum_spaces_per_executor);
static_assert(std::has_single_bit(minimum_lookup_l1_entries) &&
	std::has_single_bit(maximum_lookup_l1_entries) &&
	minimum_lookup_l1_entries <= maximum_lookup_l1_entries);
static_assert(std::bit_floor(
		maximum_code_buffer_bytes / code_bytes_per_lookup_entry) ==
		maximum_lookup_l1_entries,
	"the cap on the lookup cache is what the largest buffer asks for");

static_assert(maximum_executors * maximum_spaces_per_executor *
		(minimum_code_buffer_bytes + dispatcher_bytes) <=
	jit_memory::maximum_executable_region_bytes);

/* The first level of the lookup cache for a code buffer of this size. */
[[nodiscard]] constexpr std::size_t lookup_l1_entries_for(std::size_t buffer_bytes) noexcept
{
	const auto wanted = buffer_bytes / code_bytes_per_lookup_entry;
	if (wanted < minimum_lookup_l1_entries)
		return minimum_lookup_l1_entries;
	return std::bit_floor(wanted);
}

namespace detail {

[[nodiscard]] constexpr std::size_t round_up(std::size_t bytes) noexcept
{
	return (bytes + executable_granule_bytes - 1U) /
		executable_granule_bytes * executable_granule_bytes;
}

/* What one context holds for a code buffer of `buffer` bytes and a first
 * level of `l1_entries`. */
[[nodiscard]] constexpr std::size_t retained_with(std::size_t buffer,
	std::size_t l1_entries) noexcept
{
	return buffer + dispatcher_bytes + software_tlb_bytes +
		call_return_resident_bytes + l1_entries * lookup_entry_bytes +
		buffer / code_metadata_divisor + code_page_registry_bytes +
		maximum_tracked_pages_for(buffer) * tracked_page_entry_bytes;
}

/* ... with the first level the buffer is given. */
[[nodiscard]] constexpr std::size_t retained_for(std::size_t buffer) noexcept
{
	return retained_with(buffer, lookup_l1_entries_for(buffer));
}

[[nodiscard]] constexpr bool pair_valid(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	return total_bytes != 0 && per_executor_bytes != 0 && executors != 0 &&
		executors <= maximum_executors;
}

[[nodiscard]] constexpr JitCacheGeometry uncapped_geometry(std::size_t total_bytes,
	unsigned executors, std::size_t per_executor_bytes) noexcept
{
	if (!pair_valid(total_bytes, executors, per_executor_bytes))
		return {};
	const auto each = std::min(per_executor_bytes, total_bytes / executors);
	for (auto spaces = maximum_spaces_per_executor;
	     spaces >= minimum_spaces_per_executor; spaces /= 2) {
		const auto share = each / spaces;
		/* The largest buffer the share holds: retained_for only grows with
		 * the buffer, so the buffers that fit are a prefix of the granules. */
		if (retained_for(minimum_code_buffer_bytes) > share)
			continue;
		std::size_t low = minimum_code_buffer_bytes / executable_granule_bytes;
		std::size_t high = maximum_code_buffer_bytes / executable_granule_bytes;
		while (low < high) {
			const auto middle = (low + high + 1) / 2;
			if (retained_for(middle * executable_granule_bytes) <= share)
				low = middle;
			else
				high = middle - 1;
		}
		const auto buffer = low * executable_granule_bytes;
		if (buffer < preferred_code_buffer_bytes &&
		    spaces / 2 >= minimum_spaces_per_executor)
			continue;
		return {.executors = executors,
			.spaces_per_executor = spaces,
			.code_buffer_bytes = buffer,
			.lookup_l1_entries = lookup_l1_entries_for(buffer)};
	}
	return {};
}

[[nodiscard]] constexpr JitCacheGeometry cap_executable_region(
	JitCacheGeometry geometry) noexcept
{
	if (!geometry.valid())
		return geometry;
	const auto spaces = geometry.executors * geometry.spaces_per_executor;
	const auto per_space = jit_memory::maximum_executable_region_bytes /
		spaces / executable_granule_bytes * executable_granule_bytes;
	geometry.code_buffer_bytes = std::min(
		geometry.code_buffer_bytes, per_space - dispatcher_bytes);
	geometry.lookup_l1_entries = lookup_l1_entries_for(geometry.code_buffer_bytes);
	return geometry;
}

} // namespace detail

constexpr bool JitCacheGeometry::valid() const noexcept
{
	return executors != 0 && executors <= maximum_executors &&
		spaces_per_executor >= minimum_spaces_per_executor &&
		spaces_per_executor <= maximum_spaces_per_executor &&
		code_buffer_bytes >= minimum_code_buffer_bytes &&
		code_buffer_bytes <= maximum_code_buffer_bytes &&
		code_buffer_bytes % executable_granule_bytes == 0 &&
		std::has_single_bit(lookup_l1_entries) &&
		lookup_l1_entries >= minimum_lookup_l1_entries &&
		lookup_l1_entries <= maximum_lookup_l1_entries;
}

constexpr std::size_t JitCacheGeometry::executable_bytes_per_space() const noexcept
{
	return detail::round_up(code_buffer_bytes) + dispatcher_bytes;
}

constexpr std::size_t JitCacheGeometry::retained_bytes_per_space() const noexcept
{
	return detail::retained_with(code_buffer_bytes, lookup_l1_entries);
}

constexpr std::size_t JitCacheGeometry::executable_bytes() const noexcept
{
	return valid() ?
		executors * spaces_per_executor * executable_bytes_per_space() : 0;
}

constexpr std::size_t JitCacheGeometry::total_bytes() const noexcept
{
	return valid() ?
		executors * spaces_per_executor * retained_bytes_per_space() : 0;
}

/* The reduction in executable bytes alone, for replacing the executable
 * part of the launch allowance while preserving its other charges. */
[[nodiscard]] constexpr std::size_t executable_region_savings(
	std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes = default_cache_budget_per_executor) noexcept
{
	const auto uncapped = detail::uncapped_geometry(
		total_bytes, executors, per_executor_bytes);
	return uncapped.executable_bytes() -
		detail::cap_executable_region(uncapped).executable_bytes();
}

} // namespace uml::cpu::x86_64::jit
