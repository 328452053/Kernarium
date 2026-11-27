// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include "cpu/x86_64/gadgets/guest_sampler.hpp"

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

#include <mach/mach_types.h>

/*
 * The sampler behind guest_sampler.hpp: only guest_sampler.cpp includes this
 * in the product. A test builds that file again with
 * UML_X86_GUEST_SAMPLER_TESTING (target
 * uml_x86_64_guest_sampler_test_variant, the way the static MMU's test
 * variants are built), which opens the controls and inspection below; the
 * product object has none of them.
 */
namespace uml::cpu::x86_64::gadgets::diagnostics {

/* The guest block a sample landed in. */
struct SampledBlock final {
	std::uint64_t generation{};
	std::uint64_t begin{};
	std::uint64_t end{};
	std::uint64_t thread{};
	ExecutionMode mode{};
};

/* What each table keeps; each counts what it refused. */
struct SamplerCapacities final {
	/* Distinct sampled blocks. */
	std::size_t blocks{std::size_t{1} << 20};
	/* (epoch, generation, page, content) records. */
	std::size_t pages{std::size_t{1} << 20};
	/* Distinct page contents with their executed ranges. */
	std::size_t code{std::size_t{1} << 18};
	/* Distinct host and gadget program counters, and cached names. */
	std::size_t host{std::size_t{1} << 16};
	std::size_t gadgets{std::size_t{1} << 16};
	std::size_t symbols{std::size_t{1} << 17};
};

struct SamplerOptions final {
	std::string path;
	unsigned hz{1000};
#ifdef UML_X86_GUEST_SAMPLER_TESTING
	SamplerCapacities capacities;
	/* Whether to start the periodic sampling thread. */
	bool thread{true};
	/* Fail the way creating the thread fails, after the signals are blocked. */
	bool fail_worker_start{};
#endif
};

struct SamplerStatistics final {
	std::uint64_t passes{};
	std::uint64_t samples{};
	/* Samples inside a native run, and those outside one. */
	std::uint64_t guest{};
	std::uint64_t host{};
	std::uint64_t translations{};
	std::uint64_t pages{};
	std::uint64_t dropped_blocks{};
	std::uint64_t dropped_pages{};
	std::uint64_t dropped_code{};
	std::uint64_t dropped_host{};
	std::uint64_t dropped_gadgets{};
	/* Executors beyond the 256 a pass takes, counted at each pass. */
	std::uint64_t skipped_carriers{};
	/* Profile writes that failed; the previous profile stays. */
	std::uint64_t failed_dumps{};
};

struct GuestSamplingSlot final {
	/* A send right held for as long as the slot names the thread, so the
	 * port name cannot be reused by another thread meanwhile. Written by the
	 * executing thread under the sampler's slot mutex; read by the sampler
	 * under it. */
	thread_act_t thread{};
	/* The innermost run published on the thread, or null outside one. */
	std::atomic<const SampledRun *> run{};
};

/* The product object keeps the sampler to itself: its functions are local
 * to guest_sampler.cpp, and only the hooks of guest_sampler.hpp are exported.
 * The test variant names them. */
#ifndef UML_X86_GUEST_SAMPLER_TESTING
namespace {
#endif

/* "PATH" or "PATH:HZ"; nothing when the setting is absent or empty. */
[[nodiscard]] std::optional<SamplerOptions> sampler_options_from_setting(
	const char *setting);

class GuestSampler final {
public:
	explicit GuestSampler(SamplerOptions options);
	~GuestSampler();
	GuestSampler(const GuestSampler &) = delete;
	GuestSampler &operator=(const GuestSampler &) = delete;

	[[nodiscard]] GuestSamplingSlot *add();
	/* Writes the profile when the last slot goes, after the pass in flight
	 * has counted its samples. */
	void remove(GuestSamplingSlot &slot) noexcept;
	/* Names the calling thread as the slot's carrier. */
	void bind(GuestSamplingSlot &slot) noexcept;
	/* A translation: its pages' digests, protection and runs, and the byte
	 * ranges it covers. */
	void translated(const TranslatedCode &code,
		::uml::memory::GuestAddressSpace &memory,
		void *execution_context) noexcept;
	/* Stops the thread and writes the profile. */
	void finish() noexcept;

#ifdef UML_X86_GUEST_SAMPLER_TESTING
	/* Test controls and inspection. */
	struct Hooks final {
		/* Between choosing a carrier and suspending it. */
		std::function<void()> before_suspend;
		/* After every carrier is resumed, before the samples count. */
		std::function<void()> before_aggregate;
		/* Make the next profile write fail after its bytes were written. */
		bool fail_write{};
	};
	Hooks hooks;

	/* One pass over every carrier. */
	void pass();
	/* One sample of a block. */
	void record(const SampledBlock &block) noexcept;
	/* One sample of a program counter, in a native run or outside one. */
	void record_pc(std::uintptr_t pc, bool in_run) noexcept;
	[[nodiscard]] SamplerStatistics statistics() const;
	/* The program counters whose names the dumps have kept. */
	[[nodiscard]] std::size_t symbol_cache_size() const noexcept;
	/* Rewrites the profile file. */
	void dump() noexcept;
#endif

private:
	struct PageKey final {
		std::uint64_t epoch{};
		std::uint64_t generation{};
		std::uint64_t page{};
		bool operator==(const PageKey &) const noexcept = default;
	};
	struct PageKeyHash final {
		[[nodiscard]] std::size_t operator()(const PageKey &key) const noexcept
		{
			return static_cast<std::size_t>(
				key.epoch * 0x1656'67b1'9e37'79f9ULL ^
				key.generation * 0x9e37'79b9'7f4a'7c15ULL ^
				key.page * 0xc2b2'ae3d'27d4'eb4fULL);
		}
	};
	struct PageRecord final {
		std::uint64_t digest{};
		/* The stamp the digest was taken at, when the memory has one. */
		std::uint64_t stamp_identity{};
		std::uint64_t stamp_version{};
		std::uint64_t run_begin{};
		std::uint64_t run_end{};
		bool readable{};
		bool writable{};
		bool executable{};
		bool immutable{};
		bool capped{};
	};
	/* The contents one page held over time, the newest last. */
	struct PageEntry final {
		std::vector<PageRecord> records;
	};
	struct BlockKey final {
		std::uint64_t epoch{};
		SampledBlock block;
		/* The content of the block's first page when it was sampled. */
		std::uint64_t digest{};
		bool operator==(const BlockKey &other) const noexcept
		{
			return epoch == other.epoch && digest == other.digest &&
				block.generation == other.block.generation &&
				block.begin == other.block.begin &&
				block.end == other.block.end &&
				block.thread == other.block.thread &&
				block.mode == other.block.mode;
		}
	};
	struct BlockKeyHash final {
		[[nodiscard]] std::size_t operator()(const BlockKey &key) const noexcept
		{
			return static_cast<std::size_t>(
				key.epoch * 0x1656'67b1'9e37'79f9ULL ^
				key.digest * 0xff51'afd7'ed55'8ccdULL ^
				key.block.generation * 0x9e37'79b9'7f4a'7c15ULL ^
				key.block.begin * 0xc2b2'ae3d'27d4'eb4fULL ^
				key.block.end * 0x1656'67b1'9e37'79f9ULL ^
				key.block.thread);
		}
	};
	struct Target final {
		thread_act_t thread{};
	};
	struct Raw final {
		std::uintptr_t pc{};
		bool read{};
		bool in_run{};
		SampledBlock block{};
	};
	/* Merged [begin, end) byte offsets within one page's content. */
	using Ranges = std::vector<std::pair<std::uint16_t, std::uint16_t>>;

	[[nodiscard]] const SamplerCapacities &capacities() const noexcept;
	void run();
#ifndef UML_X86_GUEST_SAMPLER_TESTING
	void pass();
	void dump() noexcept;
#endif
	void sample(const Target &target, Raw &raw) noexcept;
	void record_locked(const SampledBlock &block);
	void count_pc_locked(std::uintptr_t pc, bool in_run);
	[[nodiscard]] std::optional<PageRecord> page_record(
		const TranslatedCode &code, std::uint64_t page,
		::uml::memory::GuestAddressSpace &memory, void *execution_context);
	void add_range(Ranges &ranges, std::uint16_t begin, std::uint16_t end);

	SamplerOptions options_;
	std::chrono::nanoseconds period_;
	/* A pass from enumeration to the count of its samples, and the dump the
	 * last slot's removal makes after it. */
	std::mutex pass_mutex_;
	/* The carriers: held across the suspension of a thread, so nothing a
	 * suspended thread may hold is taken under it. */
	std::mutex slots_mutex_;
	std::vector<std::unique_ptr<GuestSamplingSlot>> slots_;
	std::vector<Target> targets_;
	std::vector<Raw> raws_;
	/* The tables, taken by the executing threads at a translation and by the
	 * sampler outside every suspension. */
	mutable std::mutex tables_mutex_;
	std::mutex dump_mutex_;
	/* Counts the times the last slot went and a new one came: the guest
	 * kernel of a restarted runtime numbers its address spaces afresh. */
	std::atomic<std::uint64_t> epoch_{};
	std::unordered_map<BlockKey, std::uint64_t, BlockKeyHash> blocks_;
	std::unordered_map<PageKey, PageEntry, PageKeyHash> pages_;
	std::size_t page_records_{};
	std::unordered_map<std::uint64_t, Ranges> code_;
	std::unordered_map<std::uintptr_t, std::uint64_t> host_;
	std::unordered_map<std::uintptr_t, std::uint64_t> gadget_;
	std::unordered_map<std::uintptr_t, std::string> symbols_;
	SamplerStatistics statistics_{};
	std::atomic_bool stop_{};
	std::thread worker_;
};

#ifndef UML_X86_GUEST_SAMPLER_TESTING
} // namespace
#endif

} // namespace uml::cpu::x86_64::gadgets::diagnostics
