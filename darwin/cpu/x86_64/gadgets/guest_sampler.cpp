// SPDX-License-Identifier: GPL-2.0-or-later
#include "guest_sampler.hpp"

#include "cpu/x86_64/code_page_digest.hpp"
#include "cpu/x86_64/gadgets/native_entry.hpp"

#include <dlfcn.h>
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <iterator>

namespace uml::cpu::x86_64::gadgets::diagnostics {
namespace {

constexpr std::size_t maximum_carriers = 256;
/* The most pages a protection run is followed to on each side of a page. */
constexpr std::size_t run_page_limit = 64;
/* The most ranges one page's content keeps; the closest pair merges. */
constexpr std::size_t range_limit = 64;
constexpr auto dump_period = std::chrono::seconds{5};

[[nodiscard]] std::string host_symbol(std::uintptr_t pc)
{
	Dl_info info{};
	if (dladdr(reinterpret_cast<const void *>(pc), &info) == 0)
		return "??";
	if (info.dli_sname != nullptr) {
		std::string name = info.dli_sname;
		if (!name.empty() && name.front() == '_')
			name.erase(name.begin());
		return name;
	}
	std::string image = info.dli_fname != nullptr ? info.dli_fname : "??";
	if (const auto slash = image.rfind('/'); slash != std::string::npos)
		image.erase(0, slash + 1);
	return image + " (no symbol)";
}

[[nodiscard]] const char *mode_name(ExecutionMode mode) noexcept
{
	return mode == ExecutionMode::long64 ? "long64" : "compat32";
}

} // namespace

std::optional<SamplerOptions> sampler_options_from_setting(const char *setting)
{
	if (setting == nullptr || *setting == '\0')
		return std::nullopt;
	SamplerOptions options;
	options.path = setting;
	const auto colon = options.path.rfind(':');
	if (colon != std::string::npos && colon + 1 < options.path.size() &&
	    std::all_of(options.path.begin() + static_cast<std::ptrdiff_t>(colon) + 1,
		    options.path.end(),
		    [](char c) { return c >= '0' && c <= '9'; })) {
		options.hz = static_cast<unsigned>(
			std::strtoul(options.path.c_str() + colon + 1, nullptr, 10));
		options.path.erase(colon);
	}
	if (options.path.empty())
		return std::nullopt;
	return options;
}

GuestSampler::GuestSampler(SamplerOptions options)
	: options_{std::move(options)},
	  period_{std::chrono::nanoseconds{
		  1'000'000'000 / std::max(options_.hz, 1U)}}
{
	targets_.reserve(maximum_carriers);
	raws_.reserve(maximum_carriers);
	if (!options_.thread)
		return;
	/* Host signals are the guest's interrupts and must never be delivered
	 * to this thread; it inherits the blocked mask. */
	sigset_t all;
	sigset_t previous;
	sigfillset(&all);
	pthread_sigmask(SIG_BLOCK, &all, &previous);
	worker_ = std::thread{[this] { run(); }};
	pthread_sigmask(SIG_SETMASK, &previous, nullptr);
}

GuestSampler::~GuestSampler()
{
	finish();
}

GuestSamplingSlot *GuestSampler::add()
{
	auto slot = std::make_unique<GuestSamplingSlot>();
	const std::scoped_lock lock{slots_mutex_};
	slots_.push_back(std::move(slot));
	return slots_.back().get();
}

void GuestSampler::bind(GuestSamplingSlot &slot) noexcept
{
	const auto self = pthread_mach_thread_np(pthread_self());
	if (slot.thread == self)
		return;
	const std::scoped_lock lock{slots_mutex_};
	if (slot.thread != MACH_PORT_NULL)
		mach_port_deallocate(mach_task_self(), slot.thread);
	slot.thread = mach_thread_self();
}

void GuestSampler::remove(GuestSamplingSlot &slot) noexcept
{
	bool last = false;
	{
		const std::scoped_lock lock{slots_mutex_};
		if (slot.thread != MACH_PORT_NULL)
			mach_port_deallocate(mach_task_self(), slot.thread);
		std::erase_if(slots_, [&](const auto &held) {
			return held.get() == &slot;
		});
		last = slots_.empty();
	}
	/* The emulator leaves through _Exit(), which skips atexit(), but the end
	 * of a run retires every executor first. Writing the profile when the
	 * last one goes keeps what was sampled since the previous periodic dump,
	 * all of a run shorter than one. */
	if (last)
		dump();
}

void GuestSampler::run()
{
	auto next = std::chrono::steady_clock::now();
	auto next_dump = next + dump_period;
	while (!stop_.load(std::memory_order_relaxed)) {
		pass();
		next += period_;
		const auto now = std::chrono::steady_clock::now();
		if (now >= next_dump) {
			dump();
			next_dump = now + dump_period;
		}
		if (next < now)
			next = now;
		std::this_thread::sleep_until(next);
	}
}

void GuestSampler::sample(const Target &target, Raw &raw) noexcept
{
	/* Between suspend and resume nothing may lock or allocate: the suspended
	 * thread can hold any lock, the allocator's included. */
	if (thread_suspend(target.thread) != KERN_SUCCESS)
		return;
	arm_thread_state64_t state{};
	mach_msg_type_number_t count = ARM_THREAD_STATE64_COUNT;
	const bool read = thread_get_state(target.thread, ARM_THREAD_STATE64,
		reinterpret_cast<thread_state_t>(&state), &count) == KERN_SUCCESS;
	raw.read = read;
	raw.pc = read ?
		static_cast<std::uintptr_t>(arm_thread_state64_get_pc(state)) : 0;
	/* A published run is alive while its thread is inside the bracket the
	 * run belongs to, and a suspended thread cannot leave it. */
	const auto *run = target.slot != nullptr ?
		target.slot->run.load(std::memory_order_acquire) : nullptr;
	if (read && run != nullptr && run->context != nullptr &&
	    run->cpu != nullptr) {
		raw.in_run = true;
		raw.block.generation = run->generation;
		raw.block.begin = run->context->program_begin;
		raw.block.end = run->context->program_end;
		raw.block.thread = run->cpu->fs_base;
		raw.block.mode = run->cpu->execution_mode;
	}
	thread_resume(target.thread);
}

void GuestSampler::pass()
{
	{
		const std::scoped_lock lock{slots_mutex_};
		/* One sample per carrier thread, attributed to the slot running
		 * native code on it if there is one. */
		targets_.clear();
		raws_.clear();
		for (const auto &slot : slots_) {
			if (slot->thread == MACH_PORT_NULL)
				continue;
			auto target = std::find_if(targets_.begin(), targets_.end(),
				[&](const Target &held) {
					return held.thread == slot->thread;
				});
			if (target == targets_.end()) {
				if (targets_.size() == targets_.capacity())
					continue;
				targets_.push_back({slot->thread, nullptr});
				target = targets_.end() - 1;
			}
			if (slot->run.load(std::memory_order_acquire) != nullptr)
				target->slot = slot.get();
		}
		for (const auto &target : targets_) {
			Raw raw;
			sample(target, raw);
			raws_.push_back(raw);
		}
	}
	{
		const std::scoped_lock lock{tables_mutex_};
		++statistics_.passes;
	}
	for (const auto &raw : raws_) {
		if (!raw.read)
			continue;
		if (raw.in_run)
			record(raw.block);
		record_host(raw.pc, raw.in_run);
	}
}

void GuestSampler::record(const SampledBlock &block) noexcept
{
	try {
		const std::scoped_lock lock{tables_mutex_};
		const BlockKey key{block};
		if (const auto found = blocks_.find(key); found != blocks_.end()) {
			++found->second;
			return;
		}
		if (blocks_.size() >= options_.block_capacity) {
			++statistics_.dropped_blocks;
			return;
		}
		blocks_.emplace(key, 1);
	} catch (...) {
		const std::scoped_lock lock{tables_mutex_};
		++statistics_.dropped_blocks;
	}
}

void GuestSampler::record_host(std::uintptr_t pc, bool in_run) noexcept
{
	try {
		const std::scoped_lock lock{tables_mutex_};
		++statistics_.samples;
		if (in_run) {
			++statistics_.guest;
			++gadget_[pc];
		} else {
			++statistics_.host;
			++host_[pc];
		}
	} catch (...) {
	}
}

void GuestSampler::add_range(Ranges &ranges, std::uint16_t begin,
	std::uint16_t end)
{
	if (begin >= end)
		return;
	/* Every range that touches or overlaps the new one joins it. */
	auto first = std::find_if(ranges.begin(), ranges.end(),
		[&](const auto &held) { return held.second >= begin; });
	auto last = first;
	while (last != ranges.end() && last->first <= end) {
		begin = std::min(begin, last->first);
		end = std::max(end, last->second);
		++last;
	}
	first = ranges.erase(first, last);
	ranges.insert(first, {begin, end});
	if (ranges.size() <= range_limit)
		return;
	/* Past the limit the two ranges with the smallest gap merge, which
	 * over-states the covered bytes by that gap. */
	std::size_t closest = 0;
	for (std::size_t index = 1; index + 1 < ranges.size(); ++index)
		if (ranges[index + 1].first - ranges[index].second <
		    ranges[closest + 1].first - ranges[closest].second)
			closest = index;
	ranges[closest].second = ranges[closest + 1].second;
	ranges.erase(ranges.begin() + static_cast<std::ptrdiff_t>(closest) + 1);
}

std::optional<GuestSampler::PageRecord> GuestSampler::page_record(
	const TranslatedCode &code, std::uint64_t page,
	::uml::memory::GuestAddressSpace &memory, void *execution_context)
{
	std::uint64_t identity = 0;
	std::uint64_t version = 0;
	bool immutable = false;
	bool stamped = false;
	::uml::memory::ExtendedCodePageStamp extended{};
	if (memory.extended_code_page_stamp(page, execution_context, extended)) {
		identity = extended.stamp.identity;
		version = extended.stamp.version;
		immutable = extended.immutable;
		stamped = true;
	} else {
		::uml::memory::CodePageStamp plain{};
		if (memory.code_page_stamp(page, execution_context, plain)) {
			identity = plain.identity;
			version = plain.version;
			stamped = true;
		}
	}
	const PageKey key{code.generation, page};
	bool known = false;
	{
		const std::scoped_lock lock{tables_mutex_};
		if (const auto found = pages_.find(key); found != pages_.end()) {
			known = true;
			if (stamped && found->second.stamp_identity == identity &&
			    found->second.stamp_version == version)
				return found->second;
		}
	}
	/* The page's content is read and hashed outside the table's lock. */
	std::array<std::byte, code_page_size> bytes;
	if (!memory.fetch(page, bytes))
		return std::nullopt;
	PageRecord record;
	record.digest = code_page_digest(bytes);
	record.stamp_identity = identity;
	record.stamp_version = version;
	record.immutable = immutable;
	record.writable = memory.validate_access(
		page, 1, ::uml::memory::MemoryAccess::write);
	/* The run of pages around this one that the host sees with the same
	 * protection. The guest kernel's own mapping boundaries are not visible
	 * to the host, so a run can span several. */
	const auto same_protection = [&](std::uint64_t other) {
		return memory.validate_access(other, 1,
			::uml::memory::MemoryAccess::read) &&
			memory.validate_access(other, 1,
				::uml::memory::MemoryAccess::write) == record.writable;
	};
	record.run_begin = page;
	for (std::size_t index = 0; index < run_page_limit; ++index) {
		if (record.run_begin == 0 ||
		    !same_protection(record.run_begin - code_page_size))
			break;
		record.run_begin -= code_page_size;
		record.capped = record.capped || index + 1 == run_page_limit;
	}
	record.run_end = page + code_page_size;
	for (std::size_t index = 0; index < run_page_limit; ++index) {
		if (record.run_end + code_page_size < record.run_end ||
		    !same_protection(record.run_end))
			break;
		record.run_end += code_page_size;
		record.capped = record.capped || index + 1 == run_page_limit;
	}
	const std::scoped_lock lock{tables_mutex_};
	if (!known && pages_.size() >= options_.page_capacity) {
		++statistics_.dropped_pages;
		return record;
	}
	pages_[key] = record;
	statistics_.pages = pages_.size();
	return record;
}

void GuestSampler::translated(const TranslatedCode &code,
	::uml::memory::GuestAddressSpace &memory,
	void *execution_context) noexcept
{
	try {
		{
			const std::scoped_lock lock{tables_mutex_};
			++statistics_.translations;
		}
		if (code.length == 0)
			return;
		const auto last = code.address + code.length - 1;
		for (auto page = code.address & ~std::uint64_t{code_page_size - 1};
		     page <= last; page += code_page_size) {
			const auto record = page_record(
				code, page, memory, execution_context);
			if (record) {
				const auto begin = std::max(code.address, page) - page;
				const auto end = std::min(
					code.address + code.length, page + code_page_size) - page;
				const std::scoped_lock lock{tables_mutex_};
				const auto found = code_.find(record->digest);
				if (found != code_.end())
					add_range(found->second,
						static_cast<std::uint16_t>(begin),
						static_cast<std::uint16_t>(end));
				else if (code_.size() >= options_.code_capacity)
					++statistics_.dropped_code;
				else
					add_range(code_[record->digest],
						static_cast<std::uint16_t>(begin),
						static_cast<std::uint16_t>(end));
			}
			if (page + code_page_size < page)
				break;
		}
	} catch (...) {
		const std::scoped_lock lock{tables_mutex_};
		++statistics_.dropped_code;
	}
}

SamplerStatistics GuestSampler::statistics() const
{
	const std::scoped_lock lock{tables_mutex_};
	return statistics_;
}

void GuestSampler::finish() noexcept
{
	stop_.store(true, std::memory_order_relaxed);
	if (worker_.joinable())
		worker_.join();
	dump();
}

void GuestSampler::dump() noexcept
{
	if (options_.path.empty())
		return;
	try {
		const std::scoped_lock dump_lock{dump_mutex_};
		struct Block final {
			SampledBlock block;
			std::uint64_t count;
		};
		std::vector<Block> blocks;
		std::vector<std::pair<PageKey, PageRecord>> pages;
		std::vector<std::pair<std::uint64_t, Ranges>> code;
		std::vector<std::pair<std::uintptr_t, std::uint64_t>> host;
		std::vector<std::pair<std::uintptr_t, std::uint64_t>> gadgets;
		SamplerStatistics statistics;
		{
			const std::scoped_lock lock{tables_mutex_};
			statistics = statistics_;
			blocks.reserve(blocks_.size());
			for (const auto &[key, count] : blocks_)
				blocks.push_back({key.block, count});
			/* Only pages a sampled block lies on are written: the rest are
			 * known by their digests alone. */
			for (const auto &entry : blocks_) {
				const auto &block = entry.first.block;
				for (auto page = block.begin & ~std::uint64_t{code_page_size - 1};
				     page < std::max(block.end, block.begin + 1);
				     page += code_page_size) {
					if (const auto found = pages_.find(
						    {block.generation, page}); found != pages_.end())
						pages.emplace_back(found->first, found->second);
					if (page + code_page_size < page)
						break;
				}
			}
			code.assign(code_.begin(), code_.end());
			host.assign(host_.begin(), host_.end());
			gadgets.assign(gadget_.begin(), gadget_.end());
		}
		std::ranges::sort(blocks, [](const auto &a, const auto &b) {
			return a.count != b.count ? a.count > b.count :
				a.block.begin < b.block.begin;
		});
		std::ranges::sort(pages, [](const auto &a, const auto &b) {
			return a.first.generation != b.first.generation ?
				a.first.generation < b.first.generation :
				a.first.page < b.first.page;
		});
		pages.erase(std::unique(pages.begin(), pages.end(),
			[](const auto &a, const auto &b) {
				return a.first == b.first;
			}), pages.end());
		std::ranges::sort(code, [](const auto &a, const auto &b) {
			return a.first < b.first;
		});
		const auto digest_of = [&](std::uint64_t generation,
					   std::uint64_t page) -> std::uint64_t {
			const auto found = std::lower_bound(pages.begin(), pages.end(),
				std::pair<std::uint64_t, std::uint64_t>{generation, page},
				[](const auto &entry, const auto &wanted) {
					return entry.first.generation != wanted.first ?
						entry.first.generation < wanted.first :
						entry.first.page < wanted.second;
				});
			return found != pages.end() &&
				found->first.generation == generation &&
				found->first.page == page ? found->second.digest : 0;
		};

		const auto name_of = [&](std::uintptr_t pc) -> const std::string & {
			auto [entry, inserted] = symbols_.try_emplace(pc);
			if (inserted)
				entry->second = host_symbol(pc);
			return entry->second;
		};
		std::unordered_map<std::string, std::uint64_t> host_names;
		std::unordered_map<std::string, std::uint64_t> gadget_names;
		for (const auto &[pc, count] : host)
			host_names[name_of(pc)] += count;
		for (const auto &[pc, count] : gadgets)
			gadget_names[name_of(pc)] += count;
		const auto ranked = [](const auto &names) {
			std::vector<std::pair<std::uint64_t, std::string>> list;
			for (const auto &[name, count] : names)
				list.emplace_back(count, name);
			std::ranges::sort(list, std::greater{});
			return list;
		};

		const auto temporary = options_.path + ".tmp";
		std::FILE *out = std::fopen(temporary.c_str(), "we");
		if (out == nullptr)
			return;
		const auto llu = [](std::uint64_t value) {
			return static_cast<unsigned long long>(value);
		};
		std::fprintf(out,
			"# x86 guest code samples\tpasses %llu\tsamples %llu\t"
			"guest %llu\thost %llu\ttranslations %llu\t"
			"dropped blocks %llu\tdropped pages %llu\tdropped code %llu\n",
			llu(statistics.passes), llu(statistics.samples),
			llu(statistics.guest), llu(statistics.host),
			llu(statistics.translations), llu(statistics.dropped_blocks),
			llu(statistics.dropped_pages), llu(statistics.dropped_code));
		std::fprintf(out, "# block\tcount\tgeneration\tbegin\tend\tmode\t"
			"thread\tdigest\n");
		for (const auto &entry : blocks) {
			const auto &block = entry.block;
			std::fprintf(out, "block\t%llu\t%llu\t%#llx\t%#llx\t%s\t%#llx\t"
				"%#llx\n", llu(entry.count), llu(block.generation),
				llu(block.begin), llu(block.end), mode_name(block.mode),
				llu(block.thread),
				llu(digest_of(block.generation,
					block.begin & ~std::uint64_t{code_page_size - 1})));
		}
		std::fprintf(out, "# page\tgeneration\taddress\tdigest\tprotection\t"
			"immutable\trun begin\trun end\tcapped\n");
		for (const auto &[key, record] : pages)
			std::fprintf(out, "page\t%llu\t%#llx\t%#llx\t%s\t%d\t%#llx\t"
				"%#llx\t%d\n", llu(key.generation), llu(key.page),
				llu(record.digest), record.writable ? "rwx" : "r-x",
				record.immutable ? 1 : 0, llu(record.run_begin),
				llu(record.run_end), record.capped ? 1 : 0);
		std::fprintf(out, "# code\tdigest\tbyte ranges within the page\n");
		for (const auto &[digest, ranges] : code) {
			std::fprintf(out, "code\t%#llx\t", llu(digest));
			for (std::size_t index = 0; index < ranges.size(); ++index)
				std::fprintf(out, "%s%x-%x", index == 0 ? "" : ",",
					static_cast<unsigned>(ranges[index].first),
					static_cast<unsigned>(ranges[index].second));
			std::fputc('\n', out);
		}
		std::fprintf(out, "# host\tcount\tsymbol\n");
		for (const auto &[count, name] : ranked(host_names))
			std::fprintf(out, "host\t%llu\t%s\n", llu(count), name.c_str());
		std::fprintf(out, "# gadget\tcount\tsymbol\n");
		for (const auto &[count, name] : ranked(gadget_names))
			std::fprintf(out, "gadget\t%llu\t%s\n", llu(count), name.c_str());
		std::fclose(out);
		std::rename(temporary.c_str(), options_.path.c_str());
	} catch (...) {
	}
}

GuestSampler *global_sampler() noexcept
{
	/* Never destroyed: carriers may still enter and leave while the process
	 * exits, and their slots live in the sampler. */
	static GuestSampler *const instance = []() -> GuestSampler * {
		auto options = sampler_options_from_setting(
			std::getenv("DARWIN_UML_X86_GUEST_SAMPLES"));
		if (!options)
			return nullptr;
		try {
			auto *created = new GuestSampler{std::move(*options)};
			std::atexit([] { global_sampler()->finish(); });
			return created;
		} catch (...) {
			return nullptr;
		}
	}();
	return instance;
}

GuestSamplingSlot *guest_sampling_register() noexcept
{
	auto *sampler = global_sampler();
	if (sampler == nullptr)
		return nullptr;
	try {
		return sampler->add();
	} catch (...) {
		return nullptr;
	}
}

void guest_sampling_unregister(GuestSamplingSlot &slot) noexcept
{
	global_sampler()->remove(slot);
}

void guest_sampling_enter(GuestSamplingSlot &slot, const SampledRun &run) noexcept
{
	global_sampler()->bind(slot);
	slot.run.store(&run, std::memory_order_release);
}

void guest_sampling_leave(GuestSamplingSlot &slot, const SampledRun *outer) noexcept
{
	slot.run.store(outer, std::memory_order_release);
}

void guest_sampling_translated(const TranslatedCode &code,
	::uml::memory::GuestAddressSpace &memory,
	void *execution_context) noexcept
{
	global_sampler()->translated(code, memory, execution_context);
}

} // namespace uml::cpu::x86_64::gadgets::diagnostics
