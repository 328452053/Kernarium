// SPDX-License-Identifier: GPL-2.0-or-later
#include "shared_mutex_contract.hpp"
#include "slotted_shared_mutex.hpp"

#include <atomic>
#include <cstddef>
#include <mutex>
#include <set>
#include <shared_mutex>
#include <thread>
#include <vector>

namespace {

using uml::memory::SlottedSharedMutex;
using uml::testing::shared_mutex_contract::expect;

constexpr const char *lock_name = "slotted shared mutex";

/* Threads that run at once count in slots of their own, so their readers
 * touch no common line: that is what the lock is for. */
[[nodiscard]] bool live_threads_take_separate_slots()
{
	constexpr unsigned threads = 8;
	std::mutex mutex;
	std::set<std::size_t> slots;
	std::atomic<unsigned> arrived{};
	std::vector<std::thread> running;
	for (unsigned index = 0; index < threads; ++index) {
		running.emplace_back([&] {
			const auto slot = SlottedSharedMutex::thread_slot();
			{
				std::lock_guard lock{mutex};
				slots.insert(slot);
			}
			/* Stay alive until every thread has its slot. */
			arrived.fetch_add(1);
			(void)uml::testing::waitUntil(
				[&] { return arrived.load() == threads; },
				std::chrono::seconds{10});
		});
	}
	for (auto &thread : running)
		thread.join();
	return expect(lock_name, slots.size() == threads,
		"two live threads shared a reader slot");
}

/* A thread keeps its slot, so a second shared hold on it counts twice and a
 * writer waits for both releases. */
[[nodiscard]] bool a_thread_may_hold_twice()
{
	SlottedSharedMutex mutex;
	const auto before = SlottedSharedMutex::thread_slot();
	mutex.lock_shared();
	mutex.lock_shared();
	const bool same_slot = SlottedSharedMutex::thread_slot() == before;
	mutex.unlock_shared();
	const bool kept_out = !mutex.try_lock();
	mutex.unlock_shared();
	const bool admitted = mutex.try_lock();
	if (admitted)
		mutex.unlock();
	return expect(lock_name, same_slot, "a thread changed its slot") &&
		expect(lock_name, kept_out,
			"a writer entered beside a second hold") &&
		expect(lock_name, admitted, "a writer was refused a free lock");
}

/* Threads past the slot count share slots. Two holders in one slot are two
 * readers, and the writer waits for both. */
[[nodiscard]] bool threads_that_share_a_slot_both_hold()
{
	SlottedSharedMutex mutex;
	std::atomic<bool> release_first{false};
	std::atomic<bool> first_holds{false};
	std::atomic<std::size_t> first_slot{SlottedSharedMutex::slot_count};
	std::thread first{[&] {
		first_slot.store(SlottedSharedMutex::thread_slot());
		std::shared_lock hold{mutex};
		first_holds.store(true);
		(void)uml::testing::waitUntil(
			[&] { return release_first.load(); },
			std::chrono::seconds{10});
	}};
	const bool first_ready = uml::testing::waitUntil(
		[&] { return first_holds.load(); }, std::chrono::seconds{10});

	/* Each new thread takes the next slot; within one round of them one
	 * lands on the first thread's. */
	bool shared_slot = false;
	bool kept_out_by_both = false;
	bool kept_out_by_first = false;
	for (std::size_t round = 0;
	     first_ready && !shared_slot &&
	     round <= SlottedSharedMutex::slot_count; ++round) {
		std::thread probe{[&] {
			if (SlottedSharedMutex::thread_slot() != first_slot.load())
				return;
			shared_slot = true;
			mutex.lock_shared();
			kept_out_by_both = !mutex.try_lock();
			mutex.unlock_shared();
			kept_out_by_first = !mutex.try_lock();
		}};
		probe.join();
	}
	release_first.store(true);
	first.join();
	const bool admitted = mutex.try_lock();
	if (admitted)
		mutex.unlock();
	return expect(lock_name, first_ready, "the first holder never started") &&
		expect(lock_name, shared_slot, "no thread landed on a used slot") &&
		expect(lock_name, kept_out_by_both,
			"a writer entered beside two holders of one slot") &&
		expect(lock_name, kept_out_by_first,
			"one holder's release freed the other's hold") &&
		expect(lock_name, admitted, "a writer was refused a free lock");
}

/* A writer marks every slot before it looks for readers. One refused by a
 * reader on another thread takes its marks back, so readers on every other
 * slot are admitted at once, and a writer that holds the lock turns them away
 * only until it unlocks. */
[[nodiscard]] bool a_refused_writer_leaves_readers_admitted()
{
	SlottedSharedMutex mutex;
	std::atomic<bool> holding{};
	std::atomic<bool> release{};
	std::thread reader{[&] {
		mutex.lock_shared();
		holding.store(true);
		(void)uml::testing::waitUntil([&] { return release.load(); },
			std::chrono::seconds{10});
		mutex.unlock_shared();
	}};
	(void)uml::testing::waitUntil([&] { return holding.load(); },
		std::chrono::seconds{10});
	const bool refused = !mutex.try_lock();
	const bool admitted_after_refusal = mutex.try_lock_shared();
	if (admitted_after_refusal)
		mutex.unlock_shared();
	release.store(true);
	reader.join();

	mutex.lock();
	bool turned_away = true;
	std::thread probe{[&] {
		turned_away = !mutex.try_lock_shared();
		if (!turned_away)
			mutex.unlock_shared();
	}};
	probe.join();
	mutex.unlock();
	const bool admitted_after_unlock = mutex.try_lock_shared();
	if (admitted_after_unlock)
		mutex.unlock_shared();
	return expect(lock_name, holding.load(), "the reader never started") &&
		expect(lock_name, refused, "a writer entered beside a reader") &&
		expect(lock_name, admitted_after_refusal,
			"a refused writer left readers turned away") &&
		expect(lock_name, turned_away,
			"a reader entered beside a writer") &&
		expect(lock_name, admitted_after_unlock,
			"an unlocked writer left readers turned away");
}

} // namespace

int main()
{
	using namespace uml::testing::shared_mutex_contract;
	const bool passed =
		writers_exclude_readers_and_each_other<SlottedSharedMutex>(
			lock_name) &&
		readers_hold_the_lock_together<SlottedSharedMutex>(lock_name) &&
		a_waiting_writer_is_not_starved<SlottedSharedMutex>(lock_name) &&
		live_threads_take_separate_slots() && a_thread_may_hold_twice() &&
		threads_that_share_a_slot_both_hold() &&
		a_refused_writer_leaves_readers_admitted();
	return passed ? 0 : 1;
}
