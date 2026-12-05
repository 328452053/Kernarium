// SPDX-License-Identifier: GPL-2.0-or-later
#include "jit_cache_geometry.hpp"

#include "cpu/jit_memory/executable_memory.hpp"
#include "cpu/x86_64/code_page_registry.hpp"

#include <algorithm>
#include <bit>
#include <limits>
#include <mutex>

namespace uml::cpu::x86_64::jit {

static_assert(executable_granule_bytes == ::uml::cpu::jit_memory::host_page_bytes);
static_assert(dispatcher_bytes % executable_granule_bytes == 0);
static_assert(maximum_executors * maximum_spaces_per_executor *
		(minimum_code_buffer_bytes + dispatcher_bytes) <=
	::uml::cpu::jit_memory::maximum_executable_region_bytes);
static_assert(minimum_code_buffer_bytes % executable_granule_bytes == 0 &&
	preferred_code_buffer_bytes % executable_granule_bytes == 0 &&
	maximum_code_buffer_bytes % executable_granule_bytes == 0);
static_assert(minimum_code_buffer_bytes <= preferred_code_buffer_bytes &&
	preferred_code_buffer_bytes <= maximum_code_buffer_bytes);
static_assert(minimum_spaces_per_executor >= 1 &&
	minimum_spaces_per_executor <= maximum_spaces_per_executor);
static_assert(code_page_registry_bytes >= CodePageRegistry::fixed_bytes,
	"the registry's fixed storage is charged to every context");
static_assert(std::has_single_bit(minimum_lookup_l1_entries) &&
	std::has_single_bit(maximum_lookup_l1_entries) &&
	minimum_lookup_l1_entries <= maximum_lookup_l1_entries);
static_assert(std::bit_floor(
		maximum_code_buffer_bytes / code_bytes_per_lookup_entry) ==
		maximum_lookup_l1_entries,
	"the cap on the lookup cache is what the largest buffer asks for");

namespace {

[[nodiscard]] constexpr std::size_t round_up(std::size_t bytes) noexcept
{
	return (bytes + executable_granule_bytes - 1U) /
		executable_granule_bytes * executable_granule_bytes;
}

/* What one context holds for a code buffer of `buffer` bytes and a first
 * level of `l1_entries`. */
[[nodiscard]] std::size_t retained_with(std::size_t buffer,
	std::size_t l1_entries) noexcept
{
	return buffer + dispatcher_bytes + software_tlb_bytes +
		call_return_resident_bytes + l1_entries * lookup_entry_bytes +
		buffer / code_metadata_divisor + code_page_registry_bytes +
		maximum_tracked_pages_for(buffer) * tracked_page_entry_bytes;
}

/* ... with the first level the buffer is given. */
[[nodiscard]] std::size_t retained_for(std::size_t buffer) noexcept
{
	return retained_with(buffer, lookup_l1_entries_for(buffer));
}

[[nodiscard]] bool pair_valid(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	return total_bytes != 0 && per_executor_bytes != 0 && executors != 0 &&
		executors <= maximum_executors;
}

} // namespace

std::size_t lookup_l1_entries_for(std::size_t buffer_bytes) noexcept
{
	const auto wanted = buffer_bytes / code_bytes_per_lookup_entry;
	if (wanted < minimum_lookup_l1_entries)
		return minimum_lookup_l1_entries;
	return std::bit_floor(wanted);
}

bool JitCacheGeometry::valid() const noexcept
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

std::size_t JitCacheGeometry::executable_bytes_per_space() const noexcept
{
	return round_up(code_buffer_bytes) + round_up(dispatcher_bytes);
}

std::size_t JitCacheGeometry::retained_bytes_per_space() const noexcept
{
	return retained_with(code_buffer_bytes, lookup_l1_entries);
}

std::size_t JitCacheGeometry::executable_bytes() const noexcept
{
	return valid() ?
		executors * spaces_per_executor * executable_bytes_per_space() : 0;
}

std::size_t JitCacheGeometry::total_bytes() const noexcept
{
	return valid() ?
		executors * spaces_per_executor * retained_bytes_per_space() : 0;
}

JitCacheGeometry derive_jit_cache_geometry(std::size_t total_bytes,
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
		/* Keep the context count selected by the budget and leave room
		 * for each dispatcher inside the executable-region ceiling. */
		const auto executable_share =
			::uml::cpu::jit_memory::maximum_executable_region_bytes /
			(executors * spaces) / executable_granule_bytes *
			executable_granule_bytes;
		const auto capped_buffer = std::min(buffer,
			executable_share - dispatcher_bytes);
		return {.executors = executors,
			.spaces_per_executor = spaces,
			.code_buffer_bytes = capped_buffer,
			.lookup_l1_entries = lookup_l1_entries_for(capped_buffer)};
	}
	return {};
}

bool JitCacheRegistry::publish(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	if (!pair_valid(total_bytes, executors, per_executor_bytes))
		return false;
	if (!region_route_)
		return true;
	const auto geometry =
		derive_jit_cache_geometry(total_bytes, executors, per_executor_bytes);
	if (!geometry.valid())
		return false;
	std::lock_guard lock{mutex_};
	if (published_)
		return total_bytes_ == total_bytes && executors_ == executors &&
			per_executor_bytes_ == per_executor_bytes;
	published_ = true;
	total_bytes_ = total_bytes;
	executors_ = executors;
	per_executor_bytes_ = per_executor_bytes;
	geometry_ = geometry;
	return true;
}

bool JitCacheRegistry::publishable(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) const noexcept
{
	if (!pair_valid(total_bytes, executors, per_executor_bytes))
		return false;
	if (!region_route_)
		return true;
	if (!derive_jit_cache_geometry(total_bytes, executors, per_executor_bytes)
			.valid())
		return false;
	std::lock_guard lock{mutex_};
	return !published_ ||
		(total_bytes_ == total_bytes && executors_ == executors &&
			per_executor_bytes_ == per_executor_bytes);
}

bool JitCacheRegistry::commit(std::size_t region_bytes, std::size_t total_bytes,
	unsigned executors, std::size_t per_executor_bytes) noexcept
{
	if (!pair_valid(total_bytes, executors, per_executor_bytes))
		return false;
	if (!region_route_)
		return true;
	const auto geometry =
		derive_jit_cache_geometry(total_bytes, executors, per_executor_bytes);
	if (!geometry.valid() || region_bytes < geometry.executable_bytes())
		return false;
	std::lock_guard lock{mutex_};
	if (published_ && !(total_bytes_ == total_bytes && executors_ == executors &&
			per_executor_bytes_ == per_executor_bytes))
		return false;
	published_ = true;
	total_bytes_ = total_bytes;
	executors_ = executors;
	per_executor_bytes_ = per_executor_bytes;
	geometry_ = geometry;
	if (!committed_) {
		committed_ = true;
		region_bytes_ = region_bytes;
	}
	return true;
}

std::optional<JitCommittedBudget> JitCacheRegistry::committed() const noexcept
{
	std::lock_guard lock{mutex_};
	if (!committed_)
		return std::nullopt;
	return JitCommittedBudget{region_bytes_, total_bytes_, executors_,
		per_executor_bytes_, geometry_};
}

bool JitCacheRegistry::acquire() noexcept
{
	if (!region_route_)
		return true;
	std::lock_guard lock{mutex_};
	if (!committed_ || live_executors_ >= geometry_.executors)
		return false;
	++live_executors_;
	return true;
}

void JitCacheRegistry::release() noexcept
{
	if (!region_route_)
		return;
	std::lock_guard lock{mutex_};
	if (live_executors_ != 0)
		--live_executors_;
}

JitCacheRegistry &process_jit_cache_registry() noexcept
{
	[[clang::no_destroy]] static JitCacheRegistry value{
		::uml::cpu::jit_memory::debugger_route()};
	return value;
}

bool set_jit_cache_budget(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	return process_jit_cache_registry().publish(
		total_bytes, executors, per_executor_bytes);
}

bool jit_cache_budget_publishable(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	return process_jit_cache_registry().publishable(
		total_bytes, executors, per_executor_bytes);
}

std::optional<JitCacheGeometry> published_jit_cache_geometry() noexcept
{
	if (const auto committed = process_jit_cache_registry().committed())
		return committed->geometry;
	return std::nullopt;
}

bool acquire_jit_executor() noexcept
{
	return process_jit_cache_registry().acquire();
}

void release_jit_executor() noexcept
{
	process_jit_cache_registry().release();
}

} // namespace uml::cpu::x86_64::jit
