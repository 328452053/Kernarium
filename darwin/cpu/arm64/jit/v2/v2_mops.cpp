// SPDX-License-Identifier: GPL-2.0-or-later
#include "cpu/arm64/jit/v2/v2_mops.hpp"

#include "cpu/arm64/detail/memory_copy_set.hpp"

namespace uml::cpu::arm64::jit::v2 {

bool decode_mops_stage(std::uint32_t word, MopsStage &stage) noexcept
{
	const auto mops = detail::decode_mops(word);
	if (!mops.recognized || !mops.valid)
		return false;
	stage = mops.stage == 0U   ? MopsStage::prologue
		: mops.stage == 1U ? MopsStage::main
				   : MopsStage::epilogue;
	return true;
}

std::size_t mops_sequence_length(std::span<const std::uint32_t> words) noexcept
{
	if (words.size() < 3U)
		return 1;
	const auto mops = detail::decode_mops(words[0]);
	if (!mops.recognized || !mops.valid || mops.stage != 0U)
		return 1;
	if (words[1] != detail::mops_stage_word(words[0], mops.family, 1U) ||
	    words[2] != detail::mops_stage_word(words[0], mops.family, 2U))
		return 1;
	return 3;
}

namespace {

void marshal_operand(UnitBuilder &unit, unsigned reg, unsigned slot) noexcept
{
	if (!guest_in_host(reg)) {
		unit.load_guest(scratch1, reg);
		reg = scratch1;
	}
	unit.emit(encode::store_x(reg, 31, slot));
}

void restore_operand(UnitBuilder &unit, unsigned reg, unsigned slot) noexcept
{
	if (guest_in_host(reg)) {
		unit.emit(encode::load_x(reg, 31, slot));
	} else {
		unit.emit(encode::load_x(scratch1, 31, slot));
		unit.store_guest(scratch1, reg);
	}
}

} // namespace

void lower_mops(UnitBuilder &unit, std::uint32_t first, std::uint32_t index,
		std::size_t length, bool streaming) noexcept
{
	if (length != 1U && length != 3U) {
		unit.fail();
		return;
	}
	const bool resumable = length == 3U && !unit.unlinked() && !streaming;
	const auto mops = detail::decode_mops(first);
	if (resumable) {
		/* Keep the guest operands live for the terminal exit. These slots
		 * hold private copies until the slow bridge admits the transfer. */
		marshal_operand(unit, mops.destination, UML_V2_SLOT_SITE);
		marshal_operand(unit, mops.count, UML_V2_SLOT_SPILL);
		if (mops.source == 31U || guest_in_host(mops.source))
			unit.emit(encode::move_x(scratch0, mops.source));
		else
			unit.load_guest(scratch0, mops.source);
	}
	const auto leave = unit.emit_forward(encode::branch, FixupKind::branch26);
	SiteRecord site;
	site.instruction = first;
	site.index = static_cast<std::uint8_t>(index);
	site.helper = length == 3U ? Helper::mops_sequence : Helper::mops;
	site.terminal_only = true;
	if (resumable) {
		site.helper = Helper::mops_resumable;
		site.resume_word = static_cast<std::uint16_t>(unit.here());
		site.terminal_only = false;
	}
	unit.add_site(static_cast<std::uint16_t>(leave), no_word, site);
	if (resumable) {
		restore_operand(unit, mops.destination, UML_V2_SLOT_SITE);
		restore_operand(unit, mops.count, UML_V2_SLOT_SPILL);
		if (mops.family != detail::MopsFamily::set) {
			if (guest_in_host(mops.source))
				unit.emit(encode::move_x(mops.source, scratch2));
			else
				unit.store_guest(scratch2, mops.source);
		}
		unit.link_exit(ExitKind::end, index + 2U,
			       unit.pc() + 4U * (index + 3U));
	}
	/* An epilogue's stores are the unit's direct stores where the legacy
	 * backend's are: those of a sequence it fuses (the epilogue is its third
	 * word), and not those of an epilogue it leaves to the helper alone. */
	if (length == 3U)
		unit.note_store(index + 2U);
}

} // namespace uml::cpu::arm64::jit::v2
