// SPDX-License-Identifier: GPL-2.0-or-later
#include "cpu/jit_memory/executable_memory.hpp"
#include "cpu/jit_memory/executable_memory_testing.hpp"
#include "require.hpp"

#include <sys/mman.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <mutex>
#include <thread>

/* While the check of a prepared region has its fault handlers installed, a
 * fault on another thread is not the check's: a jump from it would land on the
 * checker's stack. It goes to the disposition that was there before the check,
 * as it would have without one, and the check still answers a fault of its own
 * with a failed preparation. This runs in its own process: a preparation that
 * fails spends the region. */
namespace {

namespace jit_memory = ::uml::cpu::jit_memory;
namespace hooks = ::uml::cpu::jit_memory::testing;
using uml::testing::require;

constexpr std::size_t kib = 1024U;
constexpr auto bound = std::chrono::seconds{5};

void *guarded_page = MAP_FAILED;
std::size_t page_bytes = 0;

/* The disposition in place before the check: it makes the page readable, so
 * the faulting load runs again and ends. */
std::atomic<int> earlier_faults{0};
std::atomic<int> earlier_signal{0};

void earlier_handler(int number, siginfo_t *, void *)
{
	earlier_signal.store(number);
	earlier_faults.fetch_add(1);
	(void)mprotect(guarded_page, page_bytes, PROT_READ);
}

std::mutex gate;
std::condition_variable gate_changed;
bool faulter_released = false;
bool faulter_done = false;
std::atomic<bool> window_answered{false};

/* Another thread of the process, faulting while the check runs. */
void faulter()
{
	{
		std::unique_lock lock{gate};
		gate_changed.wait(lock, [] { return faulter_released; });
	}
	const volatile char *page = static_cast<const volatile char *>(guarded_page);
	(void)*page;
	{
		std::lock_guard lock{gate};
		faulter_done = true;
	}
	gate_changed.notify_all();
}

/* Runs on the checking thread inside the check's window: lets the other thread
 * fault and waits until it has been answered. */
void fault_elsewhere() noexcept
{
	std::unique_lock lock{gate};
	faulter_released = true;
	gate_changed.notify_all();
	window_answered.store(
		gate_changed.wait_for(lock, bound, [] { return faulter_done; }));
}

/* The executable mapping can be read but not fetched from, so the check's own
 * code faults. */
void unrunnable(void *executable, std::size_t bytes) noexcept
{
	(void)mprotect(executable, bytes, PROT_READ);
}

void a_fault_on_another_thread_goes_to_the_earlier_disposition()
{
	page_bytes = static_cast<std::size_t>(getpagesize());
	guarded_page = mmap(nullptr, page_bytes, PROT_NONE,
		MAP_ANON | MAP_PRIVATE, -1, 0);
	require(guarded_page != MAP_FAILED, "no guarded page");

	struct sigaction earlier {};
	earlier.sa_sigaction = earlier_handler;
	earlier.sa_flags = SA_SIGINFO;
	sigemptyset(&earlier.sa_mask);
	require(sigaction(SIGBUS, &earlier, nullptr) == 0 &&
			sigaction(SIGSEGV, &earlier, nullptr) == 0,
		"no earlier handlers");

	hooks::set_blessing(unrunnable);
	hooks::set_check_probe(fault_elsewhere);
	std::thread other{faulter};
	const auto status = jit_memory::prepare_debugger_region(100 * kib);
	other.join();

	require(window_answered.load(),
		"the fault on the other thread was not answered");
	require(earlier_faults.load() == 1,
		"the other thread's fault did not reach the earlier disposition once");
	require(earlier_signal.load() == SIGBUS || earlier_signal.load() == SIGSEGV,
		"the earlier disposition took a signal that is no fault");
	require(status == jit_memory::RegionStatus::failed,
		"the check's own fault did not fail the preparation");
	require(!jit_memory::available(), "a failed region is available");

	/* The dispositions are the earlier ones again. */
	for (const int number : {SIGBUS, SIGSEGV}) {
		struct sigaction now {};
		require(sigaction(number, nullptr, &now) == 0 &&
				(now.sa_flags & SA_SIGINFO) != 0 &&
				now.sa_sigaction == earlier_handler,
			"the earlier disposition was not restored");
	}
}

} // namespace

int main()
{
	try {
		a_fault_on_another_thread_goes_to_the_earlier_disposition();
		std::puts("JIT debugger fault thread tests passed");
		return EXIT_SUCCESS;
	} catch (const std::exception &error) {
		return std::fprintf(stderr, "JIT debugger fault thread test failed: %s\n",
			error.what()), EXIT_FAILURE;
	}
}
