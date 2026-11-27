// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include "cpu/x86_64/cpu_state.hpp"
#include "memory/guest_address_space.hpp"

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <map>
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
 * Statistical profile of the guest code the x86-64 gadget engine runs, taken
 * from the host.
 *
 * A host thread periodically suspends each vCPU carrier and reads its
 * registers. While the carrier is inside a native run (between
 * Executor::enter_engine and leave_engine) the run's NativeExecutionContext
 * names the guest block the gadgets are in, whichever helper they have called
 * (follow_block_link stores the block's bounds at every link). The sample is
 * that block, the address space (generation) and the guest's thread pointer
 * (FS base). A carrier outside a run is counted by host symbol.
 *
 * The guest's own paths are unknown to the host. What identifies a block's
 * file is the content of its code pages (code_page_digest.hpp), which the
 * executor records when it translates a block: the page's digest, its
 * protection and the run of pages of the same protection around it (the host
 * sees runs of pages, not the guest kernel's mappings), and, by digest, the
 * byte ranges of the page that translated code covers. tests/perf's
 * symbolize_x86_guest_samples.py joins those to the files of an image tree.
 *
 * Set DARWIN_UML_X86_GUEST_SAMPLES to PATH or PATH:HZ (default 1000 passes
 * per second) to have the profile rewritten there periodically, when the
 * last executor is retired, and at exit. Off, an executor holds a null slot
 * and each entry and exit tests it. The tables are bounded: what no longer
 * fits is counted as dropped.
 */
namespace uml::cpu::x86_64::gadgets {
struct NativeExecutionContext;
}

namespace uml::cpu::x86_64::gadgets::diagnostics {

/* What a thread publishes while it runs native code. It lives as long as the
 * run does, so the sampler may read through it while the thread is
 * suspended. */
struct SampledRun final {
	const NativeExecutionContext *context{};
	const CpuState *cpu{};
	std::uint64_t generation{};
};

/* One translation the executor made. */
struct TranslatedCode final {
	std::uint64_t generation{};
	std::uint64_t address{};
	std::uint64_t length{};
};

/* The guest block a sample landed in. */
struct SampledBlock final {
	std::uint64_t generation{};
	std::uint64_t begin{};
	std::uint64_t end{};
	std::uint64_t thread{};
	ExecutionMode mode{};
};

struct SamplerOptions final {
	std::string path;
	unsigned hz{1000};
	/* Distinct sampled blocks, (generation, page) records and page
	 * contents the tables keep; each table counts what it refused. */
	std::size_t block_capacity{std::size_t{1} << 20};
	std::size_t page_capacity{std::size_t{1} << 20};
	std::size_t code_capacity{std::size_t{1} << 18};
	/* Whether to start the periodic sampling thread. */
	bool thread{true};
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
};

/* "PATH" or "PATH:HZ"; nothing when the setting is absent or empty. */
[[nodiscard]] std::optional<SamplerOptions> sampler_options_from_setting(
	const char *setting);

struct GuestSamplingSlot final {
	/* A send right held for as long as the slot names the thread, so the
	 * port name cannot be reused by another thread meanwhile. Written by the
	 * executing thread under the sampler's slot mutex; read by the sampler
	 * under it. */
	thread_act_t thread{};
	/* The innermost run published on the thread, or null outside one. */
	std::atomic<const SampledRun *> run{};
};

class GuestSampler final {
public:
	explicit GuestSampler(SamplerOptions options);
	~GuestSampler();
	GuestSampler(const GuestSampler &) = delete;
	GuestSampler &operator=(const GuestSampler &) = delete;

	[[nodiscard]] GuestSamplingSlot *add();
	/* Writes the profile when the last slot goes. */
	void remove(GuestSamplingSlot &slot) noexcept;
	/* Names the calling thread as the slot's carrier. */
	void bind(GuestSamplingSlot &slot) noexcept;

	/* One pass over every carrier. */
	void pass();
	/* What a pass records for one sample. */
	void record(const SampledBlock &block) noexcept;
	void record_host(std::uintptr_t pc, bool in_run) noexcept;
	/* A translation: its pages' digests, protection and runs, and the byte
	 * ranges it covers. */
	void translated(const TranslatedCode &code,
		::uml::memory::GuestAddressSpace &memory,
		void *execution_context) noexcept;

	[[nodiscard]] SamplerStatistics statistics() const;
	/* Rewrites the profile file. */
	void dump() noexcept;
	/* Stops the thread and writes the profile. */
	void finish() noexcept;

private:
	struct PageKey final {
		std::uint64_t generation{};
		std::uint64_t page{};
		bool operator==(const PageKey &) const noexcept = default;
	};
	struct PageKeyHash final {
		[[nodiscard]] std::size_t operator()(const PageKey &key) const noexcept
		{
			return static_cast<std::size_t>(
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
		bool writable{};
		bool immutable{};
		bool capped{};
	};
	struct BlockKey final {
		SampledBlock block;
		bool operator==(const BlockKey &other) const noexcept
		{
			return block.generation == other.block.generation &&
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
				key.block.generation * 0x9e37'79b9'7f4a'7c15ULL ^
				key.block.begin * 0xc2b2'ae3d'27d4'eb4fULL ^
				key.block.end * 0x1656'67b1'9e37'79f9ULL ^
				key.block.thread);
		}
	};
	struct Target final {
		thread_act_t thread{};
		const GuestSamplingSlot *slot{};
	};
	struct Raw final {
		std::uintptr_t pc{};
		bool read{};
		bool in_run{};
		SampledBlock block{};
	};
	/* Merged [begin, end) byte offsets within one page's content. */
	using Ranges = std::vector<std::pair<std::uint16_t, std::uint16_t>>;

	void run();
	void sample(const Target &target, Raw &raw) noexcept;
	[[nodiscard]] std::optional<PageRecord> page_record(
		const TranslatedCode &code, std::uint64_t page,
		::uml::memory::GuestAddressSpace &memory, void *execution_context);
	void add_range(Ranges &ranges, std::uint16_t begin, std::uint16_t end);

	SamplerOptions options_;
	std::chrono::nanoseconds period_;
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
	std::unordered_map<BlockKey, std::uint64_t, BlockKeyHash> blocks_;
	std::unordered_map<PageKey, PageRecord, PageKeyHash> pages_;
	std::unordered_map<std::uint64_t, Ranges> code_;
	std::unordered_map<std::uintptr_t, std::uint64_t> host_;
	std::unordered_map<std::uintptr_t, std::uint64_t> gadget_;
	std::unordered_map<std::uintptr_t, std::string> symbols_;
	SamplerStatistics statistics_{};
	std::atomic_bool stop_{};
	std::thread worker_;
};

/* The process's sampler: null unless DARWIN_UML_X86_GUEST_SAMPLES is set. */
[[nodiscard]] GuestSampler *global_sampler() noexcept;

/* An executor's slot: null when sampling is disabled, which is the only cost
 * it then has. */
[[nodiscard]] GuestSamplingSlot *guest_sampling_register() noexcept;
void guest_sampling_unregister(GuestSamplingSlot &slot) noexcept;
/* Bracket native code on the calling thread. Runs nest: leaving publishes
 * the run that was current at entry, which the caller keeps for as long as
 * the bracket lasts. */
void guest_sampling_enter(GuestSamplingSlot &slot, const SampledRun &run) noexcept;
void guest_sampling_leave(GuestSamplingSlot &slot, const SampledRun *outer) noexcept;
void guest_sampling_translated(const TranslatedCode &code,
	::uml::memory::GuestAddressSpace &memory,
	void *execution_context) noexcept;

} // namespace uml::cpu::x86_64::gadgets::diagnostics
