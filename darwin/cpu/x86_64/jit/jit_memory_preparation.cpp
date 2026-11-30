// SPDX-License-Identifier: GPL-2.0-or-later
#include "jit_memory_preparation.hpp"

#include "cpu/jit_memory/executable_memory.hpp"

namespace uml::cpu::x86_64::jit {

namespace {

/* The process's one preparation, once it has finished. */
JitPreparedSnapshot process_snapshot;

} // namespace

void JitPreparedSnapshot::publish(std::size_t region_bytes,
	std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	if (claimed_.test_and_set(std::memory_order_acq_rel))
		return;
	value_ = Value{region_bytes, total_bytes, executors, per_executor_bytes};
	published_.store(true, std::memory_order_release);
}

bool JitPreparedSnapshot::serves(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) const noexcept
{
	if (!published_.load(std::memory_order_acquire))
		return false;
	return jit_prepared_region_serves(value_.region_bytes,
		jit_memory_region_bytes(total_bytes, executors, per_executor_bytes),
		value_.total_bytes == total_bytes && value_.executors == executors &&
			value_.per_executor_bytes == per_executor_bytes);
}

std::size_t jit_memory_region_bytes(std::size_t total_bytes,
	unsigned executors, std::size_t per_executor_bytes) noexcept
{
	return derive_jit_cache_geometry(
		total_bytes, executors, per_executor_bytes).executable_bytes();
}

JitMemoryStatus prepare_jit_memory(std::size_t total_bytes,
	unsigned executors, std::size_t per_executor_bytes) noexcept
{
	namespace owner = ::uml::cpu::jit_memory;
	if (!owner::debugger_route())
		return JitMemoryStatus::unsupported;
	const auto bytes =
		jit_memory_region_bytes(total_bytes, executors, per_executor_bytes);
	if (bytes == 0)
		return JitMemoryStatus::failed;
	/* A budget other than the one an earlier run published cannot be set
	 * again, whatever the region holds. */
	if (!jit_cache_budget_publishable(
			total_bytes, executors, per_executor_bytes))
		return JitMemoryStatus::other_settings;
	switch (owner::prepare_debugger_region(bytes)) {
	case owner::RegionStatus::ready:
		if (!set_jit_cache_budget(total_bytes, executors, per_executor_bytes))
			return JitMemoryStatus::other_settings;
		/* Only now are the region and the budget both in place. */
		process_snapshot.publish(owner::prepared_region_bytes(), total_bytes,
			executors, per_executor_bytes);
		return JitMemoryStatus::ready;
	case owner::RegionStatus::unsupported:
		return JitMemoryStatus::unsupported;
	case owner::RegionStatus::no_debugger:
		return JitMemoryStatus::no_debugger;
	case owner::RegionStatus::failed:
	case owner::RegionStatus::smaller:
		return JitMemoryStatus::failed;
	}
	return JitMemoryStatus::failed;
}

bool jit_memory_prepared_for(std::size_t total_bytes, unsigned executors,
	std::size_t per_executor_bytes) noexcept
{
	return process_snapshot.serves(total_bytes, executors, per_executor_bytes);
}

bool jit_memory_ready() noexcept
{
	return ::uml::cpu::jit_memory::available() &&
		(!::uml::cpu::jit_memory::debugger_route() ||
			published_jit_cache_geometry().has_value());
}

} // namespace uml::cpu::x86_64::jit
