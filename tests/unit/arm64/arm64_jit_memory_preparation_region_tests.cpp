// SPDX-License-Identifier: GPL-2.0-or-later
#include "cpu/arm64/jit/jit_cache_geometry.hpp"
#include "cpu/arm64/jit/jit_memory_preparation.hpp"
#include "cpu/jit_memory/executable_memory.hpp"
#include "cpu/jit_memory/executable_memory_testing.hpp"
#include "require.hpp"

#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <exception>

namespace {

namespace arm64 = uml::cpu::arm64;
using uml::testing::require;
constexpr std::size_t mib = 1024 * 1024;

void an_oversized_region_fails_before_preparation()
{
	const auto large = arm64::derive_jit_cache_geometry(2048 * mib, 8);
	require(large.valid() && large.executable_bytes() * 8 >
			uml::cpu::jit_memory::maximum_executable_region_bytes,
		"the oversized budget does not exercise the ceiling");
	require(arm64::jit_memory_region_bytes(2048 * mib, 8) == 0,
		"the arm64 preparation geometry accepted an oversized region");
	uml::cpu::jit_memory::testing::set_traced_probe([]() noexcept { return false; });
	require(arm64::prepare_jit_memory(2048 * mib, 8) ==
			arm64::JitMemoryStatus::failed,
		"the oversized arm64 request did not fail before the debugger check");
	require(!arm64::jit_memory_prepared_for(2048 * mib, 8) &&
			arm64::prepared_jit_region_bytes() == 0 &&
			arm64::jit_cache_budget_publishable(160 * mib, 2),
		"the oversized arm64 request left a region or a published budget");
	require(arm64::prepare_jit_memory(160 * mib, 2) ==
			arm64::JitMemoryStatus::no_debugger,
		"a later in-range request did not reach the debugger check");
}


} // namespace

int main()
{
	try {
		an_oversized_region_fails_before_preparation();
		std::puts("ARM64 debugger preparation ceiling: ok");
		return EXIT_SUCCESS;
	} catch (const std::exception &error) {
		std::fprintf(stderr, "%s\n", error.what());
		return EXIT_FAILURE;
	}
}
