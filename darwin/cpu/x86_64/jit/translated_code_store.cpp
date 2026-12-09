// SPDX-License-Identifier: GPL-2.0-or-later
#include "translated_code_store.hpp"
#if UML_X86_JIT_DEVICE_LAB
#include "device_lab_trace.hpp"
#endif

#include <array>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory_resource>
#include <mutex>
#include <string_view>
#include <unordered_map>

namespace uml::cpu::x86_64::jit {
namespace {

using namespace FEXCore::Context;
constexpr std::size_t segment_bytes = 64 * 1024;
constexpr std::size_t shards_count = 64;
constexpr std::size_t buckets_count = 1024;
constexpr std::size_t candidates_count = 4;

std::uint64_t mix(std::uint64_t hash, std::uint64_t word) noexcept
{
	return (hash ^ word) * 0x100000001b3ULL;
}

std::uint64_t identity(const StoreRequest &request) noexcept
{
	auto hash = mix(request.mode, request.rip % StorePageSize);
	for (const auto word : request.config.Words)
		hash = mix(hash, word);
	return hash;
}

std::uint64_t prefix(const StoreRequest &request, TranslatedCodeStore::Page page) noexcept
{
	auto hash = identity(request);
	const auto start = request.rip % StorePageSize;
	for (auto byte : page.subspan(start, std::min<std::size_t>(16, page.size() - start)))
		hash = mix(hash, byte);
	// Mix the high bits into the shard and bucket selectors.
	hash ^= hash >> 32;
	hash *= 0xd6e8feb86659fd93ULL;
	return hash ^ (hash >> 32);
}

void peak(std::atomic_size_t &maximum, std::size_t value) noexcept
{
	auto previous = maximum.load(std::memory_order_relaxed);
	while (value > previous &&
	       !maximum.compare_exchange_weak(previous, value, std::memory_order_relaxed)) {
	}
}

class SeenMemory final : public std::pmr::memory_resource {
public:
	std::atomic_size_t max_bytes{};

private:
	void *do_allocate(std::size_t bytes, std::size_t alignment) override
	{
		auto *data = std::pmr::new_delete_resource()->allocate(bytes, alignment);
		peak(max_bytes, live_.fetch_add(bytes, std::memory_order_relaxed) + bytes);
		return data;
	}

	void do_deallocate(void *data, std::size_t bytes, std::size_t alignment) override
	{
		live_.fetch_sub(bytes, std::memory_order_relaxed);
		std::pmr::new_delete_resource()->deallocate(data, bytes, alignment);
	}

	bool do_is_equal(const std::pmr::memory_resource &other) const noexcept override
	{
		return this == &other;
	}

	std::atomic_size_t live_{};
};

struct SeenBody {
	std::uint64_t generation;
	std::uint64_t mode;
	std::uint16_t offset;
	StoreConfiguration config;
	std::pmr::vector<StoreByte> bytes;
};

std::size_t aligned_size(std::size_t bytes) noexcept
{
	return (bytes + 7U) & ~std::size_t{7};
}

struct Entry {
	std::uint64_t hash;
	StoreRequest source;
	std::uint32_t size;
	std::uint32_t code_size;
	std::uint32_t entry_offset;
	std::uint16_t observations;
	std::uint16_t sites;
	bool shared_stubs;
	bool served{};
	bool reinserted{};

	const StoreByte *bytes() const noexcept
	{
		return reinterpret_cast<const StoreByte *>(this + 1);
	}

	const StoreSite *relocations() const noexcept
	{
		return reinterpret_cast<const StoreSite *>(bytes() + observations);
	}

	const std::uint8_t *code() const noexcept
	{
		return reinterpret_cast<const std::uint8_t *>(relocations() + sites);
	}
};
static_assert(alignof(Entry) <= 8 && sizeof(StoreByte) == 4 && alignof(StoreSite) == 4);

struct IndexSlot {
	std::uint64_t hash{};
	std::uint32_t offset_plus_one{};
};
static_assert(sizeof(IndexSlot) == 16);

struct Shard {
	std::mutex mutex;
	std::unique_ptr<std::byte[]> arena;
	std::array<std::array<IndexSlot, candidates_count>, buckets_count> index{};
	std::array<std::uint32_t, 15> end{};
	unsigned head{};

	auto &bucket(std::uint64_t hash) noexcept
	{
		return index[(hash / shards_count) % buckets_count];
	}

	Entry *entry(const IndexSlot &slot) noexcept
	{
		return reinterpret_cast<Entry *>(arena.get() + slot.offset_plus_one - 1);
	}
};

bool proves(const Entry &entry, TranslatedCodeStore::Page page) noexcept
{
	const auto bytes = std::span{entry.bytes(), entry.observations};
	return std::ranges::all_of(bytes, [&](StoreByte byte) {
		return __atomic_load_n(page.data() + byte.Offset, __ATOMIC_RELAXED) == byte.Value;
	});
}

} // namespace

struct TranslatedCodeStore::Impl {
	explicit Impl(StoreMode selected, unsigned segments)
		: mode{selected}, max_segments{std::clamp(segments, 1U, 15U)} {}

	bool validating() const noexcept
	{
		return mode == StoreMode::validation || mode == StoreMode::validation_own_only;
	}

	bool own_only() const noexcept
	{
		return mode == StoreMode::own_only || mode == StoreMode::validation_own_only;
	}

	bool claim(const StoreRequest &request, std::span<const StoreByte> bytes, bool count_repeat)
	{
		if (!own_only())
			return true;
		auto hash = mix(identity(request), request.generation);
		for (const auto byte : bytes)
			hash = mix(hash, (static_cast<unsigned>(byte.Offset) << 8) | byte.Value);
		std::lock_guard lock{seen_mutex};
		const auto [begin, end] = seen.equal_range(hash);
		for (auto it = begin; it != end; ++it) {
			const auto &old = it->second;
			if (old.generation == request.generation && old.mode == request.mode &&
			    old.offset == request.rip % StorePageSize && old.config == request.config &&
			    std::ranges::equal(old.bytes, bytes)) {
				if (count_repeat)
					++repeats;
				return false;
			}
		}
		seen.emplace(hash, SeenBody{
			request.generation, request.mode, static_cast<std::uint16_t>(request.rip % StorePageSize),
			request.config, {bytes.begin(), bytes.end(), &seen_memory},
		});
		return true;
	}

	unsigned segments(std::size_t shard) const noexcept
	{
		// Reserve one 64 KiB segment's charge for the index owner and shard metadata.
		return shard == 0 && max_segments == 15 ? 14 : max_segments;
	}

	void advance(Shard &shard, unsigned count, std::size_t request_bytes) noexcept
	{
		shard.head = (shard.head + 1) % count;
		const auto base = shard.head * segment_bytes;
		const auto limit = shard.end[shard.head];
		shard.end[shard.head] = 0;
		for (std::size_t offset = 0; offset < limit;) {
			auto *entry = reinterpret_cast<Entry *>(shard.arena.get() + base + offset);
			const auto size = entry->size;
			for (auto &slot : shard.bucket(entry->hash)) {
				if (slot.offset_plus_one != base + offset + 1)
					continue;
				// Compact served entries on their first eviction pass, leaving
				// room for the request that opened this segment.
				const auto position = shard.end[shard.head];
				if (entry->served && !entry->reinserted &&
				    size + position + request_bytes <= segment_bytes) {
					entry->reinserted = true;
					std::memmove(shard.arena.get() + base + position, entry, size);
					slot.offset_plus_one = static_cast<std::uint32_t>(base + position + 1);
					shard.end[shard.head] += size;
				} else {
					slot = {};
					++evictions;
				}
				break;
			}
			offset += size;
		}
	}

	StoreMode mode;
	unsigned max_segments;
	std::array<Shard, shards_count> shards;
	SeenMemory seen_memory;
	std::mutex seen_mutex;
	std::pmr::unordered_multimap<std::uint64_t, SeenBody> seen{&seen_memory};
	std::atomic_uint64_t lookups{}, placements{}, shifted{}, other_program{}, other_carrier{}, same_carrier{};
	std::atomic_uint64_t no_candidate{}, proof_misses{}, repeats{}, bucket_full{}, insert_refusals{}, evictions{};
	std::atomic_uint64_t oracle_checks{}, oracle_differences{}, placement_ns{};
	std::atomic_size_t arena_bytes{}, live_scratch{}, peak_scratch{};
};

JitCacheGeometry derive_lab_store_geometry(std::size_t class_bytes, unsigned executors) noexcept
{
	if (executors == 0 || executors > maximum_executors)
		return {};
	const auto reservation = lab_store_template_bytes + executors * lab_store_scratch_bytes_per_executor;
	if (class_bytes <= reservation)
		return {};
	const auto code_budget = class_bytes - reservation;
	return derive_jit_cache_geometry(code_budget, executors, code_budget);
}

TranslatedCodeStore::TranslatedCodeStore(StoreMode mode, unsigned segments_per_shard)
	: impl_{std::make_unique<Impl>(mode, segments_per_shard)}
{
	static_assert(sizeof(Impl) + (shards_count * 15 - 1) * segment_bytes <= lab_store_template_bytes);
}

TranslatedCodeStore::~TranslatedCodeStore() = default;

bool TranslatedCodeStore::lookup(const StoreRequest &request, Page page, StoredCode &unit,
			  std::uint64_t &producer, std::uint64_t &carrier, std::uint64_t &matched_hash) noexcept
{
	auto &store = *impl_;
	++store.lookups;
	const auto hash = prefix(request, page);
	auto &shard = store.shards[hash % shards_count];
	std::lock_guard lock{shard.mutex};
	bool found = false;
	try {
		for (const auto &slot : shard.bucket(hash)) {
			if (slot.offset_plus_one == 0 || slot.hash != hash)
				continue;
			found = true;
			const auto *entry = shard.entry(slot);
			if (entry->source.mode != request.mode || entry->source.config != request.config ||
			    entry->source.rip % StorePageSize != request.rip % StorePageSize)
				continue;
			const auto bytes = std::span{entry->bytes(), entry->observations};
			if (store.validating()) {
				// Compare against the same observation the independent
				// compiler will receive, including every decoder peek.
				unit.Bytes.assign(bytes.begin(), bytes.end());
				for (auto &byte : unit.Bytes)
					byte.Value = __atomic_load_n(page.data() + byte.Offset, __ATOMIC_RELAXED);
				if (!std::ranges::equal(bytes, unit.Bytes))
					continue;
			} else if (!proves(*entry, page)) {
				continue;
			}
			// Claim before any mutation. The claim is shared across every
			// carrier, ignores the index prefix, and survives arena eviction.
			if (!store.claim(request, bytes, false))
				return false;
			if (store.own_only() && entry->source.generation == request.generation)
				return false;
			unit.SourceRIP = entry->source.rip;
			unit.EntryOffset = entry->entry_offset;
			unit.SharedStubs = entry->shared_stubs;
			if (!store.validating())
				unit.Bytes.assign(bytes.begin(), bytes.end());
			unit.Sites.assign(entry->relocations(), entry->relocations() + entry->sites);
			unit.Code.assign(entry->code(), entry->code() + entry->code_size);
			producer = entry->source.generation;
			carrier = entry->source.carrier;
			matched_hash = hash;
			return true;
		}
	} catch (const std::bad_alloc &) {
		// A failed copy cannot create a template or refresh the source.
	}
	if (found)
		++store.proof_misses;
	else
		++store.no_candidate;
	return false;
}

void TranslatedCodeStore::compiled(const StoreRequest &request, Page page, const StoreReadRecord &reads,
			    const StoreEmission *emission, bool can_insert) noexcept
{
	auto &store = *impl_;
	if (!reads.Valid || reads.End <= reads.First) {
		++store.insert_refusals;
		return;
	}
	std::array<StoreByte, StorePageSize> recorded;
	std::size_t count{};
	for (auto offset = reads.First; offset < reads.End; ++offset) {
		if (!reads.Read[offset])
			continue;
		const auto value = reads.Values[offset];
		can_insert &= __atomic_load_n(page.data() + offset, __ATOMIC_RELAXED) == value;
		recorded[count++] = {offset, value};
	}
	const auto bytes = std::span{recorded.data(), count};
	try {
		if (!store.claim(request, bytes, true))
			return;
		if (!emission || !can_insert) {
			++store.insert_refusals;
			return;
		}
		const auto size = aligned_size(sizeof(Entry) + bytes.size_bytes() +
			emission->Sites.size_bytes() + emission->Code.size_bytes());
		if (size > segment_bytes) {
			++store.insert_refusals;
			return;
		}
		const auto hash = prefix(request, page);
		const auto shard_number = hash % shards_count;
		auto &shard = store.shards[shard_number];
		std::lock_guard lock{shard.mutex};
		auto &bucket = shard.bucket(hash);
		auto free = bucket.end();
		for (auto it = bucket.begin(); it != bucket.end(); ++it) {
			if (!it->offset_plus_one) {
				free = it;
				continue;
			}
			const auto *entry = shard.entry(*it);
			if (it->hash == hash && entry->source.mode == request.mode &&
			    entry->source.config == request.config && entry->shared_stubs == emission->SharedStubs &&
			    entry->source.rip % StorePageSize == request.rip % StorePageSize &&
			    std::ranges::equal(std::span{entry->bytes(), entry->observations}, bytes))
				return;
		}
		const auto segments = store.segments(shard_number);
		if (!shard.arena) {
			shard.arena = std::make_unique_for_overwrite<std::byte[]>(segments * segment_bytes);
			store.arena_bytes.fetch_add(segments * segment_bytes, std::memory_order_relaxed);
		}
		if (size + shard.end[shard.head] > segment_bytes) {
			store.advance(shard, segments, size);
			free = std::ranges::find_if(bucket, [](const auto &slot) { return !slot.offset_plus_one; });
		}
		if (free == bucket.end()) {
			++store.bucket_full;
			return;
		}

		const auto offset = shard.head * segment_bytes + shard.end[shard.head];
		auto *data = shard.arena.get() + offset;
		const Entry entry{
			.hash = hash, .source = request, .size = static_cast<std::uint32_t>(size),
			.code_size = static_cast<std::uint32_t>(emission->Code.size()),
			.entry_offset = emission->EntryOffset,
			.observations = static_cast<std::uint16_t>(bytes.size()),
			.sites = static_cast<std::uint16_t>(emission->Sites.size()),
			.shared_stubs = emission->SharedStubs,
		};
		std::memcpy(data, &entry, sizeof(entry));
		data += sizeof(entry);
		std::memcpy(data, bytes.data(), bytes.size_bytes());
		data += bytes.size_bytes();
		if (!emission->Sites.empty())
			std::memcpy(data, emission->Sites.data(), emission->Sites.size_bytes());
		data += emission->Sites.size_bytes();
		std::memcpy(data, emission->Code.data(), emission->Code.size_bytes());
		*free = {hash, static_cast<std::uint32_t>(offset + 1)};
		shard.end[shard.head] += size;
	} catch (const std::bad_alloc &) {
		++store.insert_refusals;
	}
}

void TranslatedCodeStore::placed(const StoreRequest &request, const StoredCode &unit,
			  std::uint64_t producer, std::uint64_t carrier, std::uint64_t hash, std::uint64_t ns) noexcept
{
	auto &store = *impl_;
	++store.placements;
	if (request.rip != unit.SourceRIP)
		++store.shifted;
	if (request.generation != producer)
		++store.other_program;
	else if (request.carrier != carrier)
		++store.other_carrier;
	else
		++store.same_carrier;
	store.placement_ns.fetch_add(ns, std::memory_order_relaxed);
	auto &shard = store.shards[hash % shards_count];
	std::lock_guard lock{shard.mutex};
	for (const auto &slot : shard.bucket(hash)) {
		if (!slot.offset_plus_one || slot.hash != hash)
			continue;
		auto *entry = shard.entry(slot);
		if (entry->source.generation == producer && entry->source.carrier == carrier &&
		    entry->source.rip == unit.SourceRIP && entry->source.mode == request.mode &&
		    entry->source.config == request.config &&
		    std::ranges::equal(std::span{entry->bytes(), entry->observations}, unit.Bytes)) {
			entry->served = true;
			break;
		}
	}
}

void TranslatedCodeStore::oracle_result(bool equal) noexcept
{
	++impl_->oracle_checks;
	if (!equal)
		++impl_->oracle_differences;
}

void TranslatedCodeStore::resize_scratch(std::size_t previous, std::size_t next) noexcept
{
	if (next > previous) {
		const auto delta = next - previous;
		peak(impl_->peak_scratch, impl_->live_scratch.fetch_add(delta, std::memory_order_relaxed) + delta);
	} else {
		impl_->live_scratch.fetch_sub(previous - next, std::memory_order_relaxed);
	}
}

StoreStatistics TranslatedCodeStore::statistics() const noexcept
{
	const auto &s = *impl_;
	return {
		s.lookups, s.placements, s.shifted, s.other_program, s.other_carrier, s.same_carrier,
		s.no_candidate, s.proof_misses, s.repeats, s.bucket_full, s.insert_refusals, s.evictions,
		s.oracle_checks, s.oracle_differences, s.placement_ns, sizeof(Impl), s.arena_bytes,
		s.seen_memory.max_bytes, s.peak_scratch,
	};
}

StoreMode TranslatedCodeStore::mode() const noexcept
{
	return impl_->mode;
}

TranslatedCodeStore *process_code_store() noexcept
{
	struct ProcessStore {
		std::unique_ptr<TranslatedCodeStore> instance;

		ProcessStore() noexcept
		{
#if UML_X86_JIT_DEVICE_LAB
			const auto *value = device_lab_store_enabled() ? "all" : nullptr;
#else
			const auto *value = std::getenv("DARWIN_UML_X86_JIT_LAB_CODE_STORE");
#endif
			if (!value)
				return;
			const auto mode = std::string_view{value};
			try {
				if (mode == "own-only")
					instance = std::make_unique<TranslatedCodeStore>(StoreMode::own_only);
				else if (mode == "all")
					instance = std::make_unique<TranslatedCodeStore>(StoreMode::all);
#if !UML_X86_JIT_DEVICE_LAB
				else if (mode == "validation")
					instance = std::make_unique<TranslatedCodeStore>(
						std::getenv("UML_X86_JIT_LAB_VALIDATE_OWN_ONLY") ?
							StoreMode::validation_own_only : StoreMode::validation);
#endif
			} catch (const std::bad_alloc &) {
				std::fprintf(stderr, "x86 JIT lab store allocation failed\n");
			}
		}

		~ProcessStore()
		{
			if (!instance)
				return;
			const auto s = instance->statistics();
			std::fprintf(stderr,
				"jit-store lookups=%llu placements=%llu shifted=%llu other-program=%llu other-carrier=%llu same-carrier=%llu "
				"no-candidate=%llu proof-misses=%llu repeat-bypasses=%llu bucket-full=%llu insert-refusals=%llu evictions=%llu "
				"oracle-checks=%llu oracle-differences=%llu placement-ns=%llu index-bytes=%zu arena-bytes=%zu "
				"peak-seen-bytes=%zu peak-scratch-bytes=%zu\n",
				s.lookups, s.placements, s.shifted, s.other_program, s.other_carrier, s.same_carrier,
				s.no_candidate, s.proof_misses, s.repeats, s.bucket_full, s.insert_refusals, s.evictions,
				s.oracle_checks, s.oracle_differences, s.placement_ns, s.index_bytes, s.arena_bytes,
				s.peak_seen_bytes, s.peak_scratch_bytes);
		}
	};
	static ProcessStore store;
	return store.instance.get();
}

} // namespace uml::cpu::x86_64::jit
