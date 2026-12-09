// SPDX-License-Identifier: GPL-2.0-or-later
#include "cpu/x86_64/jit/jit_cache_geometry.hpp"
#include "cpu/x86_64/jit/translated_code_store.hpp"

#include <array>
#include <barrier>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>

namespace {

namespace jit = uml::cpu::x86_64::jit;
using namespace FEXCore::Context;
using Page = std::array<std::uint8_t, StorePageSize>;

void require(bool condition, const char *message)
{
	if (!condition) {
		std::fprintf(stderr, "%s\n", message);
		std::exit(1);
	}
}

void proof_and_mode()
{
	jit::TranslatedCodeStore store;
	Page page{};
	page[4] = 7;
	page[31] = 11; // A peek outside the candidate prefix.
	StoreReadRecord reads;
	reads.Observe(4, 7);
	reads.Observe(31, 11);
	const std::array<std::uint8_t, 64> code{};
	store.compiled({0x1004, 0, {}}, page, reads, {4, true, {}, code});

	jit::StoreCopy copy;
	StoredCode unit;
	jit::StorePlacement placement;
	jit::StoreRequest request{0x2004, 0, {}};
	require(store.lookup(request, page, copy, unit, placement), "equal bytes missed at a shifted guest page");
	require(unit.EntryOffset == 4 && unit.SourceRIP == 0x1004 && unit.Bytes.size() == 2,
		"copy lost the entry or byte observations");
	store.placed(placement);
	page[31] ^= 1;
	require(!store.lookup(request, page, copy, unit, placement), "changed peek passed proof");
	page[31] ^= 1;
	request.mode = 1ULL << 32;
	require(!store.lookup(request, page, copy, unit, placement), "mode mismatch reused code");
	request.mode = 0;
	request.config.Words[2] = 1;
	require(!store.lookup(request, page, copy, unit, placement), "configuration mismatch reused code");
	request.config.Words[2] = 0;
	++request.rip;
	require(!store.lookup(request, page, copy, unit, placement), "misaligned entry reused code");
	reads.Observe(4, 8);
	request.rip = 0x3008;
	store.compiled(request, page, reads, {4, true, {}, code});
	require(!store.lookup(request, page, copy, unit, placement), "torn decode entered the store");
	std::puts("translated store proof, mode and configuration passed");
}

void copy_out_survives_eviction()
{
	jit::TranslatedCodeStore store;
	Page page{};
	StoreReadRecord reads;
	reads.Observe(20, 0);
	std::array<std::uint8_t, 45000> code{};
	code[44998] = 43;
	const jit::StoreRequest request{0x1000, 0, {}};
	store.compiled(request, page, reads, {4, true, {}, code});
	jit::StoreCopy copy;
	StoredCode unit;
	jit::StorePlacement placement;
	require(store.lookup(request, page, copy, unit, placement), "original copy unavailable");
	std::barrier copied{2};
	std::jthread writer([&] {
		copied.arrive_and_wait();
		Page replacement{};
		code[44998] = 69;
		for (unsigned i = 1; i <= 4096; ++i) {
			replacement[0] = static_cast<std::uint8_t>(i);
			replacement[1] = static_cast<std::uint8_t>(i >> 8);
			StoreReadRecord proof;
			proof.Observe(0, replacement[0]);
			proof.Observe(1, replacement[1]);
			store.compiled(request, replacement, proof, {4, true, {}, code});
		}
	});
	copied.arrive_and_wait();
	writer.join();
	require(unit.Code[44998] == 43, "eviction corrupted an in-flight native copy");
	store.placed(placement);
	require(!store.lookup(request, page, copy, unit, placement), "pressure did not evict the original");
	std::puts("translated store copy survived eviction under concurrent use");
}

void geometry()
{
	constexpr auto mib = 1024U * 1024U;
	constexpr auto kib = 1024U;
	const auto small = jit::plan_jit_cache(88 * mib, 6, 256 * mib);
	const auto funded = jit::plan_jit_cache(272 * mib, 6, 256 * mib);
	const auto below_floor = jit::plan_jit_cache(272 * mib - 1, 6, 256 * mib);
	const auto phone = jit::plan_jit_cache(400 * mib, 6, 256 * mib);
	const auto stock = jit::plan_jit_cache(400 * mib, 6, 256 * mib, false);
	require(small.geometry.code_buffer_bytes == 4640 * kib && small.store_bytes == 0,
		"small class paid for the store");
	require(below_floor.store_bytes == 0 && funded.geometry.code_buffer_bytes == 5616 * kib &&
		funded.store_bytes == 64 * mib + 768 * kib, "the first funded class changed");
	require(phone.geometry.code_buffer_bytes == 9392 * kib && phone.geometry.spaces_per_executor == 4 &&
		phone.geometry.lookup_l1_entries == 32768 && phone.store_bytes == 64 * mib + 768 * kib,
		"400 MiB class changed geometry");
	require(stock.store_bytes == 0 && stock.geometry.code_buffer_bytes == 11408 * kib,
		"stock geometry did not keep the full budget");
	require(phone.geometry.total_bytes() + phone.store_bytes <= 400 * mib,
		"the phone geometry overspent its class");
	require(!jit::plan_jit_cache(400 * mib, 0, 256 * mib).geometry.valid(),
		"invalid carrier count admitted");
	std::puts("translated store inside funded cache class");
}

} // namespace

int main()
{
	proof_and_mode();
	copy_out_survives_eviction();
	geometry();
}
