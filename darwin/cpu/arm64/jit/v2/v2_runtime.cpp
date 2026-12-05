// SPDX-License-Identifier: GPL-2.0-or-later
#include "cpu/arm64/jit/v2/v2_runtime.hpp"

#include "cpu/arm64/jit/v2/v2_links.hpp"

#include "cpu/arm64/code_synchronization.hpp"
#include "cpu/arm64/detail/memory_copy_set.hpp"
#include "cpu/arm64/fp_environment.hpp"
#include "cpu/arm64/jit/jit_semantic_memory.hpp"
#include "cpu/arm64/jit/jit_sme_transition.hpp"
#include "uml_darwin_guest.h"

#include <algorithm>
#include <bit>
#include <cstring>
#include <limits>
#include <new>

extern "C" {
/* The thunk and its layout table (v2_trampolines.S). */
extern const std::uint32_t uml_arm64_jit_v2_thunk[];
extern const std::uint32_t uml_arm64_jit_v2_thunk_layout[];
}

namespace uml::cpu::arm64::jit::v2 {

namespace {

/* The layout table's words: the thunk's size in bytes, then the offset of
 * each exit's entry, in this order. */
enum Layout : std::size_t {
	layout_bytes,
	layout_continued,
	layout_system_call,
	layout_memory_fault,
	layout_illegal,
	layout_breakpoint,
	layout_memory_slow,
	layout_link,
	layout_indirect,
};

[[nodiscard]] bool exit_slot(Event event, std::size_t &slot) noexcept
{
	switch (event) {
	case Event::continued:
		slot = layout_continued;
		return true;
	case Event::system_call:
		slot = layout_system_call;
		return true;
	case Event::memory_fault:
		slot = layout_memory_fault;
		return true;
	case Event::illegal_instruction:
		slot = layout_illegal;
		return true;
	case Event::breakpoint:
		slot = layout_breakpoint;
		return true;
	default:
		return false;
	}
}

} // namespace

std::span<const std::uint32_t> thunk_words() noexcept
{
	return {uml_arm64_jit_v2_thunk,
		uml_arm64_jit_v2_thunk_layout[layout_bytes] / sizeof(std::uint32_t)};
}

bool thunk_has_exit(Event event) noexcept
{
	std::size_t slot{};
	return exit_slot(event, slot);
}

std::uint32_t thunk_exit_offset(Event event) noexcept
{
	std::size_t slot{};
	return exit_slot(event, slot) ? uml_arm64_jit_v2_thunk_layout[slot] : 0U;
}

std::uint32_t thunk_memory_slow_offset() noexcept
{
	return uml_arm64_jit_v2_thunk_layout[layout_memory_slow];
}

std::uint32_t thunk_link_offset() noexcept
{
	return uml_arm64_jit_v2_thunk_layout[layout_link];
}

std::uint32_t thunk_indirect_offset() noexcept
{
	return uml_arm64_jit_v2_thunk_layout[layout_indirect];
}

bool SiteTable::reserve_more(std::size_t count) noexcept
{
	const auto needed = sites_.size() + count;
	if (needed > capacity_)
		return false;
	if (needed <= sites_.capacity())
		return true;
	try {
		/* The one buffer of the table is the funded capacity, taken at
		 * first use. A table that grew would hold its old buffer and the
		 * new at once, which the geometry did not charge. */
		sites_.reserve(capacity_);
	} catch (const std::bad_alloc &) {
		return false;
	}
	return true;
}

void SiteTable::clear() noexcept
{
	sites_.clear();
	if (sites_.capacity() > capacity_)
		std::vector<MemSite>{}.swap(sites_);
}

void SiteTable::add(const MemSite &site) noexcept
{
	sites_.push_back(site);
}

const MemSite *SiteTable::find(std::uint64_t number) const noexcept
{
	return number < sites_.size() ? &sites_[number] : nullptr;
}

namespace {

/* The site a stub that no record numbers takes the terminal exit of. */
constexpr MemSite unknown_site{.helper = Helper::fatal};

template <typename T>
[[nodiscard]] T frame_load(const std::byte *frame, unsigned offset) noexcept
{
	T value;
	std::memcpy(&value, frame + offset, sizeof(value));
	return value;
}

[[nodiscard]] bool page_contains(std::uint64_t address,
				 std::uint64_t size) noexcept
{
	constexpr std::uint64_t page = DARWIN_UML_GUEST_PAGE_SIZE;
	return size <= page - (address & (page - 1U));
}

[[nodiscard]] MopsAdmission mops_admission(const CpuState &cpu,
	const ::uml::memory::Tlb &tlb, arm64::detail::MopsFamily family,
	std::uint64_t destination, std::uint64_t count, std::uint64_t source,
	std::int64_t budget) noexcept
{
	if (budget < 0)
		return MopsAdmission::mode;
	if (count == 0)
		return MopsAdmission::resume;
	const bool copy = family != arm64::detail::MopsFamily::set;
	if ((destination >> 56) != 0 || (copy && (source >> 56) != 0))
		return MopsAdmission::tagged;
	if (!page_contains(destination, count) ||
	    (copy && !page_contains(source, count)))
		return MopsAdmission::crossing;
	const auto key = [&](std::uint64_t address) {
		return cpu.untag_data_address(address) >> DARWIN_UML_GUEST_PAGE_SHIFT;
	};
	constexpr auto mask = ::uml::memory::tlb_entry_count - 1U;
	const auto read_key = key(source);
	if (copy && tlb.entries[read_key & mask].read_page != read_key)
		return MopsAdmission::source_miss;
	const auto write_key = key(destination);
	if (tlb.entries[write_key & mask].write_page != write_key)
		return MopsAdmission::destination_miss;
	return MopsAdmission::resume;
}

[[nodiscard]] RefillResult resume_mops(const MemSite &site,
	const void *base, ::uml::memory::Tlb &tlb, std::uint64_t source,
	std::byte *frame, std::byte *saved, std::int64_t budget) noexcept
{
	const RefillResult terminal{0, reinterpret_cast<std::uint64_t>(&site)};
	const auto family = arm64::detail::decode_mops(site.instruction).family;
	auto &cpu = *frame_load<CpuState *>(frame, UML_V2_SLOT_CPU);
	auto destination = frame_load<std::uint64_t>(frame, UML_V2_SLOT_SITE);
	auto count = frame_load<std::uint64_t>(frame, UML_V2_SLOT_SPILL);
	if (mops_admission(cpu, tlb, family, destination, count, source, budget) !=
	    MopsAdmission::resume)
		return terminal;

	/* The owning executor keeps both cached translations live across this
	 * call. The epilogue uses them for one region, with no page to resolve
	 * after its first store. A failing epilogue has made no stores. */
	const auto resume = reinterpret_cast<std::uint64_t>(base) + site.resume;
	std::uint32_t flags{};
	if (execute_resumable_mops(cpu, tlb, family, {destination, count, source, flags}) !=
	    arm64::detail::MopsOutcome::complete)
		return terminal;
	std::memcpy(frame + UML_V2_SLOT_SITE, &destination, sizeof(destination));
	std::memcpy(frame + UML_V2_SLOT_SPILL, &count, sizeof(count));
	const std::uint64_t nzcv = flags;
	std::memcpy(saved + UML_V2_BRIDGE_X30 + 8, &nzcv, sizeof(nzcv));
	return {resume, source};
}

RefillResult refill(RuntimeContext *context, ::uml::memory::Tlb *tlb,
		    std::uint64_t number, std::uint64_t address,
		    std::uint64_t guest_sp, std::byte *frame, std::byte *saved,
		    std::int64_t budget) noexcept
{
	/* A stub of the one-instruction unit has its record in the context and
	 * its label in the arena that unit was placed in. */
	const bool single = number == single_site_number;
	const auto *site = single ? &context->single_site
				  : context->sites.find(number);
	if (site == nullptr)
		return {0, reinterpret_cast<std::uint64_t>(&unknown_site)};
	if (site->helper == Helper::mops_resumable)
		return resume_mops(*site, context->sites.base(), *tlb, address,
				   frame, saved, budget);
	const auto terminal = RefillResult{0, reinterpret_cast<std::uint64_t>(site)};
	/* A check that failed, not a miss: SP's alignment comes before the
	 * access, whatever the address register holds. */
	if (site->resume == 0 || (site->sp_base && (guest_sp & 15U) != 0))
		return terminal;
	/* An access the translation serves only aligned: the page being there
	 * does not admit it. */
	if ((address & (site->align() - 1U)) != 0U)
		return terminal;
	/* The page's translation serves the access only when every byte of its
	 * span is in that page: anything else (a page crossing, a fault) is for
	 * the semantic helper, which does it exactly. */
	if ((address & (DARWIN_UML_GUEST_PAGE_SIZE - 1U)) + site->span >
	    DARWIN_UML_GUEST_PAGE_SIZE)
		return terminal;
	auto *host = tlb->translate(address, site->write
						     ? ::uml::memory::Access::write
						     : ::uml::memory::Access::read);
	if (host == nullptr)
		return terminal;
	const auto *base = single ? context->single_base : context->sites.base();
	return {reinterpret_cast<std::uint64_t>(base) + site->resume,
		reinterpret_cast<std::uint64_t>(host) - address};
}

std::uint64_t terminal(::uml::cpu::arm64::CpuState *cpu, ::uml::memory::Tlb *tlb,
		       const MemSite *site, RuntimeContext *context) noexcept
{
	switch (site->helper) {
	case Helper::memory:
		/* The stub is reached for a misaligned SP before any access. */
		if (site->sp_base && (cpu->sp & 15U) != 0)
			return uml_arm64_jit_alignment_fault(cpu, tlb,
							     site->instruction);
		return uml_arm64_jit_execute_memory(cpu, tlb, site->instruction);
	case Helper::pair:
		/* The helper checks SP's alignment itself, and reports the
		 * address register as the guest has it. */
		return uml_arm64_jit_execute_pair(cpu, tlb, site->instruction);
	case Helper::ordered:
		return uml_arm64_jit_execute_ordered(cpu, tlb, site->instruction);
	case Helper::semantic:
		/* The helper raises the alignment fault itself, SP's included. */
		return uml_arm64_jit_execute_memory(cpu, tlb, site->instruction);
	case Helper::exclusive:
		/* The helper takes the reservation gate, which a unit's store
		 * publication must not hold: the dispatcher runs the word after
		 * the unit's publication, as it does for the legacy backend. */
		context->deferred_exclusive = site->instruction;
		return pack_jit_result(Event::continued, 0);
	case Helper::structure:
		/* The helper checks SP's alignment too. */
		return uml_arm64_jit_execute_simd_structure(cpu, tlb,
							    site->instruction);
	case Helper::fault:
		/* The translation that failed recorded the address and the
		 * access, as the legacy backend's own cold exit leaves them. */
		return pack_jit_result(Event::memory_fault, 0);
	case Helper::code_synchronize: {
		/* IC IVAU as the legacy backend runs it: the address is the
		 * register's, with the top byte dropped where the guest ignores
		 * it and zero for the zero register, the PC is the next
		 * instruction's, and the word counts as retired. An address the
		 * address space maps nothing at leaves a note that the executor
		 * turns into a read fault at this instruction, which it takes
		 * back from the PC and the retired count. The bridge is host
		 * C++, so it runs under the host's FP environment, which a
		 * unit that used the guest's has not restored. */
		::uml::cpu::arm64::restore_native_fp_environment(*cpu);
		const unsigned source = site->instruction & 31U;
		std::uint64_t address = 0;
		if (source != 31U) {
			address = cpu->registers[source];
			if (cpu->tbi_enabled)
				address &= (std::uint64_t{1} << 56) - 1U;
		}
		uml_arm64_guest_code_synchronize(address);
		cpu->pc += sizeof(std::uint32_t);
		return pack_jit_result(Event::continued, 1);
	}
	case Helper::mops:
		/* The legacy backend's helper, for the stage alone: the prologue
		 * formats the registers, the epilogue transfers and restarts. */
		return uml_arm64_jit_execute_mops(cpu, tlb, site->instruction, 1U);
	case Helper::mops_sequence:
	case Helper::mops_resumable:
		/* The prologue, the main stage and the epilogue, which retires
		 * the first two before it faults. */
		return uml_arm64_jit_execute_mops(cpu, tlb, site->instruction, 3U);
	case Helper::sm0_spill:
		return uml_arm64_jit_execute_sm0_spill(cpu, tlb, site->instruction);
	case Helper::sme_svcr:
		return uml_arm64_jit_write_svcr(cpu, tlb, site->instruction);
	case Helper::sme_memory:
		return uml_arm64_jit_execute_sme(cpu, tlb, site->instruction);
	case Helper::fatal:
		break;
	}
	return pack_jit_result(Event::fatal, 0);
}

} // namespace

#if UML_JIT_MEASUREMENT
MopsAdmission classify_mops_refill(const MemSite &site,
	const ::uml::memory::Tlb &tlb, std::uint64_t source,
	const std::byte *frame, std::int64_t budget) noexcept
{
	if (site.helper != Helper::mops_resumable)
		return MopsAdmission::mode;
	return mops_admission(*frame_load<CpuState *>(frame, UML_V2_SLOT_CPU), tlb,
		arm64::detail::decode_mops(site.instruction).family,
		frame_load<std::uint64_t>(frame, UML_V2_SLOT_SITE),
		frame_load<std::uint64_t>(frame, UML_V2_SLOT_SPILL),
		source, budget);
}
#endif

RuntimeContext::RuntimeContext(std::size_t site_capacity) noexcept
	: entries{&refill, &terminal}, sme_enter{&uml_arm64_jit_sme_enter},
	  sme_leave{&uml_arm64_jit_sme_leave}, sites{site_capacity}
{
}

RuntimeContext::~RuntimeContext() = default;

Installed install(jit::detail::ExecutableArena &arena, UnitBuilder &unit,
		  std::uint32_t site_base) noexcept
{
	if (!unit.number_sites(site_base))
		return {nullptr, InstallStatus::out_of_reach};
	return install(arena, unit.words(), unit.fixups());
}

Installed install(jit::detail::ExecutableArena &arena,
		  std::span<std::uint32_t> words,
		  const FixupTable &fixups) noexcept
{
	const auto place = arena.placement(words.size_bytes());
	if (!place)
		return {nullptr, InstallStatus::arena_full};
	/* Without slabs there is no thunk copy for the unit to branch to. */
	if (place.thunk == nullptr ||
	    !fixups.resolve(words, reinterpret_cast<std::uintptr_t>(place.code),
			    reinterpret_cast<std::uintptr_t>(place.thunk)))
		return {nullptr, InstallStatus::out_of_reach};
	const auto *code = arena.store(words);
	if (code != place.code)
		return {nullptr, InstallStatus::arena_full};
	return {code, InstallStatus::installed};
}

namespace {

/* Whether the unit's whole emitted extent, placed at `code`, lies at offsets
 * of 32 bits from `arena_base` (the offsets of its records' labels): the unit
 * starts at or above it (below, the difference wraps) and ends within them. */
[[nodiscard]] bool within_offsets(const UnitBuilder &unit, const void *code,
				  const void *arena_base) noexcept
{
	const auto arena = reinterpret_cast<std::uint64_t>(arena_base);
	const auto base = reinterpret_cast<std::uint64_t>(code);
	const auto code_bytes = std::uint64_t{4} * unit.here();
	return base >= arena &&
	       base - arena <=
		       std::numeric_limits<std::uint32_t>::max() - code_bytes;
}

/* The record of the stub `record` of `unit`, placed at `code` in the arena
 * based at `arena_base` (within_offsets). */
[[nodiscard]] MemSite site_record(const UnitBuilder &unit,
				  const SiteRecord &record, const void *code,
				  const void *arena_base) noexcept
{
	const auto arena = reinterpret_cast<std::uint64_t>(arena_base);
	const auto base = reinterpret_cast<std::uint64_t>(code);
	MemSite site;
	site.pc = unit.pc() + 4U * std::uint64_t{record.index};
	/* The fault and the helper leave without retiring the instruction. */
	site.refund = static_cast<std::uint32_t>(unit.length()) - record.index;
	site.instruction = record.instruction;
	site.resume = record.terminal_only
			      ? 0U
			      : static_cast<std::uint32_t>(
					base - arena +
					4U * std::uint64_t{record.resume_word});
	site.helper = record.helper;
	site.write = record.write;
	site.span = record.span;
	site.align_log2 = static_cast<std::uint8_t>(std::countr_zero(record.align));
	site.sp_base = record.sp_base;
	site.run = record.run;
	return site;
}

} // namespace

bool register_sites(SiteTable &table, const UnitBuilder &unit,
		    const void *code, std::uint32_t site_base) noexcept
{
	if (table.size() != site_base || table.base() == nullptr)
		return false;
	/* The offsets are 32 bits from the arena's base. Nothing is added
	 * otherwise. */
	if (!within_offsets(unit, code, table.base()))
		return false;
	for (const auto &record : unit.sites())
		table.add(site_record(unit, record, code, table.base()));
	return true;
}

bool register_single_site(RuntimeContext &context, const UnitBuilder &unit,
			  const void *code, const void *arena_base) noexcept
{
	if (arena_base == nullptr || unit.sites().size() > 1U ||
	    !within_offsets(unit, code, arena_base))
		return false;
	context.single_site = unit.sites().empty()
				      ? MemSite{}
				      : site_record(unit, unit.sites()[0], code,
						    arena_base);
	context.single_base = arena_base;
	return true;
}

std::uint64_t enter(::uml::cpu::arm64::CpuState &cpu, ::uml::memory::Tlb &tlb,
		    RuntimeContext &context, const void *code, std::size_t length,
		    bool step, bool tracked) noexcept
{
	if (!step) {
		const auto budget = tracked ? tracked_dispatch_budget
					    : dispatch_budget;
		return uml_arm64_jit_v2_enter(&cpu, &tlb, code, budget, budget,
					      &context);
	}
	return uml_arm64_jit_v2_enter(
		&cpu, &tlb, static_cast<const std::byte *>(code) + charge_bytes,
		step_budget, step_b0(length), &context);
}

} // namespace uml::cpu::arm64::jit::v2
