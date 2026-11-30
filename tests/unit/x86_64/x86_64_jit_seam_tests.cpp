// SPDX-License-Identifier: GPL-2.0-or-later
/* The x86-64 runtime's seam to the x86-64 JIT (darwin/runtime/x86_jit_runtime.cpp)
 * on the owner's region route, which a host test reaches without a debugger.
 * The seam is built into this test with the product's macro, so what a boot
 * asks of it is what runs here: whether the JIT is available, the preparation
 * of its executable memory, and the engines admitted to it. The process
 * prepares its one region in main, never before: every row below is in the
 * order that region allows. */
#include "cpu/jit_memory/executable_memory.hpp"
#include "cpu/x86_64/jit/fex_engine.hpp"
#include "cpu/x86_64/jit/jit_cache_geometry.hpp"
#include "cpu/x86_64/jit/jit_memory_preparation.hpp"
#include "platform/apple/host_features.hpp"
#include "runtime/x86_jit_runtime.hpp"

#include <cstddef>
#include <cstdio>
#include <string>

namespace {

namespace jit = uml::cpu::x86_64::jit;
namespace owner = uml::cpu::jit_memory;
namespace runtime = uml::runtime;
using uml::cpu::JitMemoryStatus;

constexpr std::size_t mib = 1024U * 1024U;

int failures;

void expect(bool condition, const std::string &what)
{
	if (condition)
		return;
	std::printf("FAIL %s\n", what.c_str());
	++failures;
}

constexpr std::size_t budget_bytes = 16 * mib;
constexpr unsigned budget_executors = 1;
constexpr std::size_t per_executor = jit::default_cache_budget_per_executor;

/* A host without LSE and LSE2 cannot run the engine, whatever memory it has. */
void a_host_without_the_features_prepares_nothing()
{
	const uml::platform::HostCapabilities none{};
	expect(!owner::available(), "this process already has a region");
	expect(runtime::x86_jit_prepare_memory_on(none, budget_bytes,
				budget_executors, per_executor) ==
			JitMemoryStatus::unsupported,
		"a host without the features prepared the executable memory");
	expect(!owner::available() && !jit::jit_memory_ready() &&
			!runtime::x86_jit_memory_prepared_for_on(none, budget_bytes,
				budget_executors, per_executor) &&
			!runtime::x86_jit_available_on(none),
		"a host without the features left a region or a budget behind");
	expect(!jit::published_jit_cache_geometry().has_value(),
		"a host without the features published a budget");
}

/* A host with them gets the region, and then the same answers everywhere:
 * ready, prepared for the pair, and available. */
void a_host_with_the_features_is_ready_available_and_prepared_together()
{
	const auto &host = uml::platform::apple::probed_host_capabilities();
	expect(jit::fex_engine_host_supported(host),
		"the host of the test cannot run the engine");
	expect(runtime::x86_jit_prepare_memory(budget_bytes, budget_executors,
				per_executor) == JitMemoryStatus::ready,
		"a host with the features was not prepared");
	expect(runtime::x86_jit_available() &&
			runtime::x86_jit_available_on(host) &&
			runtime::x86_jit_memory_prepared_for(budget_bytes,
				budget_executors, per_executor) &&
			runtime::x86_jit_memory_prepared_for_on(host, budget_bytes,
				budget_executors, per_executor),
		"a prepared host is not ready, available and prepared together");
}

} // namespace

int main()
{
	a_host_without_the_features_prepares_nothing();
	a_host_with_the_features_is_ready_available_and_prepared_together();
	if (failures != 0) {
		std::printf("%d failures\n", failures);
		return 1;
	}
	std::puts("x86-64 JIT seam: ok");
	return 0;
}
