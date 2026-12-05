// SPDX-License-Identifier: GPL-2.0-or-later
#include "x86_64_cpuid_cases.hpp"

#include <cstdio>

int main()
{
	namespace probe = uml::test::x86_64_cpuid;
	unsigned failures = 0;
	probe::for_each_query([&](std::uint32_t leaf, std::uint32_t subleaf) {
		if (uml::cpu::x86_64::cpuid(leaf, subleaf) != probe::baseline(leaf, subleaf)) {
			std::printf("FAIL installable archive CPUID leaf %08x subleaf %08x\n",
				leaf, subleaf);
			++failures;
		}
	});
	std::printf("Installable archive CPUID baseline failures: %u\n", failures);
	return failures == 0 ? 0 : 1;
}
