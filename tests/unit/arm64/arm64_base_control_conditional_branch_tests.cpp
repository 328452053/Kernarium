// SPDX-License-Identifier: GPL-2.0-or-later
#include "arm64_base_control_test_support.hpp"

#include "cpu/arm64/gadgets/program.hpp"

#include <algorithm>
#include <array>
#include <cstdint>
#include <set>

namespace uml::emulator::tests::base_control {
namespace {

namespace gadgets = arm64::gadgets;

void production_specialization()
{
	constexpr auto base = engine_test_code_base;
	constexpr std::int64_t displacement = 0x100;
	const auto target = base + displacement;
	std::set<std::uintptr_t> entries;
	for (unsigned condition = 0; condition < 16; ++condition) {
		const auto instruction = encode_conditional_branch(
			false, condition, displacement);
		const auto built =
			gadgets::Builder{}.build(base, std::array{instruction});
		require(built.complete && built.program.words().size() == 3U,
			"B.cond retained unexpected runtime operands");
		require(built.program.words()[1] == target &&
				built.program.words()[2] == base + 4,
			"B.cond targets were not resolved during translation");
		entries.insert(built.program.words()[0]);

		/* BC.cond (FEAT_HBC) is B.cond with its consistent-branch hint
		 * set, which has no architectural effect: the same program. */
		const auto consistent = gadgets::Builder{}.build(
			base, std::array{instruction | 0x10U});
		require(consistent.complete &&
				consistent.program.words().size() == 3U &&
				std::equal(built.program.words().begin(),
					   built.program.words().end(),
					   consistent.program.words().begin()),
			"BC.cond did not build the program of B.cond");
	}
	require(entries.size() == 15U,
		"B.cond did not select 14 conditions plus the always form");
}

} // namespace
} // namespace uml::emulator::tests::base_control

int main()
{
	uml::emulator::tests::base_control::production_specialization();
	return 0;
}
