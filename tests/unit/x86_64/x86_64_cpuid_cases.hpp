/* SPDX-License-Identifier: GPL-2.0-or-later */
#pragma once

#include "cpu/x86_64/cpuid_features.hpp"

#include <cstdint>
#include <iterator>

namespace uml::test::x86_64_cpuid {

using cpu::x86_64::CpuidResult;

/* Recorded at 3cdd0e6d before the gadget and JIT shared storage.
 * Keep this independent of the production table and brand string. */
[[nodiscard]] constexpr CpuidResult baseline(std::uint32_t leaf,
	std::uint32_t subleaf) noexcept
{
	switch (leaf) {
	case 0: return {13, 0x756e6547, 0x6c65746e, 0x49656e69};
	case 1: return {0x000306c3, 0x00000800, 0x7ed83203, 0x07888111};
	case 7:
		if (subleaf == 0)
			return {1, 0x218c0329, 0x00400000, 0x00000010};
		if (subleaf == 1)
			return {0x10, 0, 0, 0};
		return {};
	case 13:
		if (subleaf == 0)
			return {7, 832, 832, 0};
		if (subleaf == 2)
			return {256, 576, 0, 0};
		return {};
	case 0x80000000U: return {0x80000008U, 0, 0, 0};
	case 0x80000001U: return {0, 0, 0x20, 0x20100800};
	case 0x80000002U: return {0x6e72654b, 0x75697261, 0x6956206d, 0x61757472};
	case 0x80000003U: return {0x5043206c, 0x55, 0, 0};
	default: return {};
	}
}

#ifdef UML_X86_CPUID_EXPECTED_PROFILE
inline constexpr auto profile = cpu::x86_64::cpuid_profile(UML_X86_CPUID_EXPECTED_PROFILE);
#else
inline constexpr cpu::x86_64::CpuidProfile profile{};
#endif
static_assert(profile.valid);

[[nodiscard]] constexpr CpuidResult expected(std::uint32_t leaf,
	std::uint32_t subleaf) noexcept
{
	auto result = baseline(leaf, subleaf);
	const auto &features = cpu::x86_64::proposed_cpuid_features;
	for (std::size_t index = 0; index < std::size(features); ++index) {
		const auto &feature = features[index];
		if (profile.contains(index) && feature.leaf == leaf &&
		    (feature.subleaf == subleaf || leaf >= 0x80000000U))
			result.*feature.word |= feature.mask;
	}
	return result;
}

template<class Check>
void for_each_query(Check check)
{
	for (std::uint32_t leaf = 0; leaf <= 14; ++leaf)
		check(leaf, 0);
	for (std::uint32_t leaf = 0x80000000U; leaf <= 0x80000009U; ++leaf)
		check(leaf, 0);

	for (const std::uint32_t subleaf : {1U, 2U, 3U, 0xffffffffU}) {
		check(7, subleaf);
		check(13, subleaf);
	}
	for (const std::uint32_t leaf :
	     {0U, 1U, 0x80000001U, 0x80000003U, 0x80000008U, 0xffffffffU})
		check(leaf, 0xffffffffU);
}

} // namespace uml::test::x86_64_cpuid
