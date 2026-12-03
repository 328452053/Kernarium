// SPDX-License-Identifier: GPL-2.0-or-later
#include "arm64_gadget_runtime_test_support.hpp"
#include "runtime_test_route.hpp"

#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <mutex>
#include <string_view>
#include <thread>

using namespace uml::emulator::tests::gadget_runtime;
using uml::emulator::tests::JitBacking;
using uml::emulator::tests::JitMapping;
using uml::emulator::tests::require;
namespace stress = uml::cpu::arm64::gadgets::stress;

namespace {

constexpr unsigned long first_generation = 940;
constexpr std::size_t blocks = 128;
constexpr std::size_t kept = blocks / 2;

void run_blocks(Vcpu &vcpu, unsigned long generation, std::size_t first,
	std::size_t end)
{
	for (auto block = first; block < end; ++block) {
		require(run_to_system_call(vcpu.executor, vcpu.memory, generation,
			vcpu.cpu, code_base + 8 * block) == 2);
		require(vcpu.cpu.registers[0] == block);
	}
}

template <std::size_t Workers>
void retire_shared_space(unsigned long generation, bool count_locks)
{
	const auto alive = stress::live_spaces();
	const auto charged = uml::cpu::gadget_cache::ledger_state().total;
	{
		JitBacking backing{1};
		for (std::size_t block = 0; block < blocks; ++block) {
			backing.put32(block * 8, move_immediate(0, block));
			backing.put32(block * 8 + 4, system_call);
		}
		JitMapping mapping{generation, code_base, backing, 1};
		OtherSpaces others;
		for (unsigned long index = 1; index <= UML_GADGET_RESIDENT_GENERATIONS;
		     ++index)
			others.add(generation + index);

		// Keep half the bodies in use and the shared space open through trim.
		const auto keeper = std::make_unique<Vcpu>();
		run_blocks(*keeper, generation, 0, kept);
		const auto keeper_bytes = stress::open_space_bytes(generation).held;
		require(keeper_bytes != 0);
		const auto pushes = stress::limbo_pushes();
		std::mutex mutex;
		std::condition_variable change;
		std::size_t ready = 0;
		bool trim = false;
		std::array<std::size_t, Workers> acquisitions{};
		std::array<std::unique_ptr<Vcpu>, Workers> executors;
		std::array<std::thread, Workers> workers;
		for (std::size_t worker = 0; worker < Workers; ++worker) {
			workers[worker] = std::thread([&, worker] {
				auto &vcpu = executors[worker];
				vcpu = std::make_unique<Vcpu>();
				run_blocks(*vcpu, generation, 0, blocks);
				for (unsigned long offset = 1;
				     offset < UML_GADGET_RESIDENT_GENERATIONS; ++offset)
					require(run_to_system_call(vcpu->executor,
						vcpu->memory, generation + offset,
						vcpu->cpu, code_base) == 4);
				{
					std::unique_lock lock{mutex};
					++ready;
					change.notify_all();
					require(change.wait_for(lock, std::chrono::seconds{10},
						[&] { return trim; }), "trim was not released");
				}
				const auto before = stress::release_locks();
				require(run_to_system_call(vcpu->executor, vcpu->memory,
					generation + UML_GADGET_RESIDENT_GENERATIONS,
					vcpu->cpu, code_base) == 4);
				acquisitions[worker] = stress::release_locks() - before;
			});
		}
		{
			std::unique_lock lock{mutex};
			require(change.wait_for(lock, std::chrono::seconds{10},
				[&] { return ready == Workers; }), "workers did not fill their windows");
			const auto filled = stress::open_space_bytes(generation);
			require(filled.spaces == 1 && filled.held > keeper_bytes);
			require(stress::limbo_pushes() == pushes, "setup evicted a body");
			// The shared generation is oldest and idle at every trim.
			let_activity_lapse();
			trim = true;
		}
		change.notify_all();
		for (auto &worker : workers)
			worker.join();

		if (count_locks) {
			for (auto locks : acquisitions)
				require(locks == 8, "retire must acquire each occupied shard once");
		}
		const auto left = stress::open_space_bytes(generation);
		require(left.spaces == 1 && left.held == keeper_bytes,
			"retirement changed the bodies held by the remaining executor");
		require(stress::limbo_pushes() - pushes == blocks - kept,
			"each body without a holder must reach limbo once");
		const auto translated = keeper->executor.cache_diagnostics().translations;
		run_blocks(*keeper, generation, 0, kept);
		require(keeper->executor.cache_diagnostics().translations == translated);
		run_blocks(*keeper, generation, kept, blocks);
		require(keeper->executor.cache_diagnostics().translations ==
			translated + blocks - kept, "released bodies must be rebuilt");
	}
	require(stress::live_spaces() == alive);
	require(uml::cpu::gadget_cache::ledger_state().total == charged);
}

} // namespace

int main(int argc, char **argv)
{
	const uml::testing::RuntimeTestRoute runtime_route;
	require(setenv("DARWIN_UML_GADGET_SHARED_BODIES", "1", 1) == 0);
	stress::set_renewal_period(0);
	stress::set_renewal_floor(std::numeric_limits<std::size_t>::max());
	if (argc == 2 && std::string_view{argv[1]} == "locks") {
		retire_shared_space<1>(first_generation, true);
		std::puts("gadget retirement shard lock bound: ok");
	} else {
		require(argc == 1);
		for (unsigned round = 0; round < 4; ++round)
			retire_shared_space<4>(first_generation +
				round * (UML_GADGET_RESIDENT_GENERATIONS + 1), false);
		std::puts("concurrent shared gadget retirement: ok");
	}
}
