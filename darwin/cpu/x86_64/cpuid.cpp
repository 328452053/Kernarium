/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "cpu/x86_64/cpuid.hpp"

#include "cpu/guest_identity.hpp"
#include "cpu/x86_64/cpuid_features.hpp"
#include "cpu/x86_64/cpuid_layout.h"

#include <array>
#include <cstddef>

namespace uml::cpu::x86_64 {
namespace {

struct CpuidLeaf final {
	std::uint32_t leaf;
	std::uint32_t subleaf;
	CpuidResult words;

	[[nodiscard]] constexpr bool matches(std::uint32_t query_leaf,
		std::uint32_t query_subleaf) const noexcept
	{
		return leaf == query_leaf &&
			(subleaf == UML_X86_CPUID_ANY_SUBLEAF || subleaf == query_subleaf);
	}
};

static_assert(sizeof(CpuidLeaf) == UML_X86_CPUID_LEAF_SIZE);
static_assert(offsetof(CpuidLeaf, words) == UML_X86_CPUID_WORDS_OFFSET);
static_assert(offsetof(CpuidLeaf, leaf) == 0 && offsetof(CpuidLeaf, subleaf) == 4);
static_assert(offsetof(CpuidResult, eax) == 0 && offsetof(CpuidResult, ebx) == 4 &&
	offsetof(CpuidResult, ecx) == 8 && offsetof(CpuidResult, edx) == 12);

constexpr std::uint32_t any = UML_X86_CPUID_ANY_SUBLEAF;

[[nodiscard]] consteval std::uint32_t brand_word(std::size_t offset)
{
	std::uint32_t word = 0;
	for (unsigned byte = 0; byte < 4 && offset + byte < guest_cpu_model_name.size();
	     ++byte) {
		word |= static_cast<std::uint32_t>(
			static_cast<unsigned char>(guest_cpu_model_name[offset + byte]))
			<< (8U * byte);
	}
	return word;
}

[[nodiscard]] consteval CpuidResult brand_leaf(std::size_t offset)
{
	return {brand_word(offset), brand_word(offset + 4),
		brand_word(offset + 8), brand_word(offset + 12)};
}

[[nodiscard]] consteval auto make_leaves()
{
	std::array leaves{
		// GenuineIntel, followed by family 6, model 0x3c, stepping 3.
		CpuidLeaf{0, any, {13, 0x756e'6547, 0x6c65'746e, 0x4965'6e69}},
		CpuidLeaf{1, any, {0x0003'06c3, 0x0000'0800, 0x7ed8'3203, 0x0788'8111}},
		// Leaf 7 includes ERMS, FSRM and AVX-VNNI in the baseline.
		CpuidLeaf{7, 0, {1, 0x218c'0329, 0x0040'0000, 0x0000'0010}},
		CpuidLeaf{7, 1, {0x10, 0, 0, 0}},
		// XCR0 is x87+SSE+AVX. YMM_Hi128 occupies 256 bytes at offset 576.
		CpuidLeaf{13, 0, {7, 832, 832, 0}},
		CpuidLeaf{13, 1, {}},
		CpuidLeaf{13, 2, {256, 576, 0, 0}},
		CpuidLeaf{0x8000'0000U, any, {0x8000'0008U, 0, 0, 0}},
		CpuidLeaf{0x8000'0001U, any, {0, 0, 0x20, 0x2010'0800}},
		CpuidLeaf{0x8000'0002U, any, brand_leaf(0)},
		CpuidLeaf{0x8000'0003U, any, brand_leaf(16)},
		CpuidLeaf{0x8000'0004U, any, brand_leaf(32)},
		CpuidLeaf{0x8000'0008U, any, {}},
		CpuidLeaf{UML_X86_CPUID_END, 0, {}},
	};

#ifdef UML_X86_CPUID_TEST_PROFILE
	constexpr auto profile = cpuid_profile(UML_X86_CPUID_TEST_PROFILE);
	static_assert(profile.valid, "unknown, empty or repeated x86 CPUID test feature");
#else
	constexpr CpuidProfile profile{};
#endif

	for (std::size_t index = 0; index < proposed_cpuid_feature_count; ++index) {
		const auto &feature = proposed_cpuid_features[index];
		bool found = false;
		for (auto &entry : leaves) {
			if (!entry.matches(feature.leaf, feature.subleaf))
				continue;
			auto &word = entry.words.*feature.word;
			if ((word & feature.mask) != 0)
				throw "duplicate or already advertised CPUID feature";
			if (profile.contains(index))
				word |= feature.mask;
			found = true;
			break;
		}
		if (!found)
			throw "CPUID feature has no matching leaf";
	}
	return leaves;
}

} // namespace

/* The gadget loads these words directly from read-only storage. */
extern "C" [[gnu::visibility("hidden")]] constinit const auto
	uml_x86_64_cpuid_leaves = make_leaves();

CpuidResult cpuid(std::uint32_t leaf, std::uint32_t subleaf) noexcept
{
	for (const auto &entry : uml_x86_64_cpuid_leaves) {
		if (entry.leaf == UML_X86_CPUID_END)
			break;
		if (entry.matches(leaf, subleaf))
			return entry.words;
	}
	return {};
}

} // namespace uml::cpu::x86_64
