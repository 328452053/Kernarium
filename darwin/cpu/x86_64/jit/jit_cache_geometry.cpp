// SPDX-License-Identifier: GPL-2.0-or-later
#include "jit_cache_geometry.hpp"

#include "cpu/jit_memory/executable_memory.hpp"
#include "cpu/x86_64/code_page_registry.hpp"

#include <mutex>

namespace uml::cpu::x86_64::jit {

static_assert(code_page_registry_bytes >= CodePageRegistry::fixed_bytes,
	"the registry's fixed storage is charged to every context");

JitCacheGeometry derive_jit_cache_geometry(std::size_t total_bytes,
	unsigned executors, std::size_t per_executor_bytes) noexcept
{
	return detail::cap_executable_region(
		detail::uncapped_geometry(total_bytes, executors, per_executor_bytes));
}

bool JitCacheRegistry::publish(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	if (!detail::pair_valid(total_bytes, executors, per_executor_bytes))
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
	if (!detail::pair_valid(total_bytes, executors, per_executor_bytes))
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
	if (!detail::pair_valid(total_bytes, executors, per_executor_bytes))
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
