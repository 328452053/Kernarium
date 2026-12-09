// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include "jit_cache_geometry.hpp"

#include <FEXCore/Core/EmbedderCodeStore.h>

#include <memory>

namespace uml::cpu::x86_64::jit {

enum class StoreMode { off, own_only, all, validation, validation_own_only };

inline constexpr std::size_t lab_store_template_bytes = 64U * 1024U * 1024U;
/* A copy-out fits in one 64 KiB segment. Allow another 64 KiB per
 * carrier for read records, the oracle snapshot and insertion staging. */
inline constexpr std::size_t lab_store_scratch_bytes_per_executor = 128U * 1024U;

[[nodiscard]] JitCacheGeometry derive_lab_store_geometry(std::size_t class_bytes,
	unsigned executors) noexcept;

struct StoreRequest {
	std::uint64_t generation;
	std::uint64_t carrier;
	std::uint64_t rip;
	std::uint64_t mode;
	FEXCore::Context::StoreConfiguration config;
};

struct StoreStatistics {
	std::uint64_t lookups;
	std::uint64_t placements;
	std::uint64_t shifted;
	std::uint64_t other_program;
	std::uint64_t other_carrier;
	std::uint64_t same_carrier;
	std::uint64_t no_candidate;
	std::uint64_t proof_misses;
	std::uint64_t repeats;
	std::uint64_t bucket_full;
	std::uint64_t insert_refusals;
	std::uint64_t evictions;
	std::uint64_t oracle_checks;
	std::uint64_t oracle_differences;
	std::uint64_t placement_ns;
	std::size_t index_bytes;
	std::size_t arena_bytes;
	std::size_t peak_seen_bytes;
	std::size_t peak_scratch_bytes;
};

class TranslatedCodeStore final {
public:
	using Page = std::span<const std::uint8_t, FEXCore::Context::StorePageSize>;

	explicit TranslatedCodeStore(StoreMode mode, unsigned segments_per_shard = 15);
	~TranslatedCodeStore();

	bool lookup(const StoreRequest &request, Page page, FEXCore::Context::StoredCode &unit,
		    std::uint64_t &producer, std::uint64_t &carrier, std::uint64_t &hash) noexcept;
	void compiled(const StoreRequest &request, Page page,
		      const FEXCore::Context::StoreReadRecord &reads,
		      const FEXCore::Context::StoreEmission *emission, bool can_insert) noexcept;
	void placed(const StoreRequest &request, const FEXCore::Context::StoredCode &unit,
		    std::uint64_t producer, std::uint64_t carrier, std::uint64_t hash, std::uint64_t ns) noexcept;
	void oracle_result(bool equal) noexcept;
	void resize_scratch(std::size_t previous, std::size_t next) noexcept;
	[[nodiscard]] StoreStatistics statistics() const noexcept;
	[[nodiscard]] StoreMode mode() const noexcept;

private:
	struct Impl;
	std::unique_ptr<Impl> impl_;
};

[[nodiscard]] TranslatedCodeStore *process_code_store() noexcept;

} // namespace uml::cpu::x86_64::jit
