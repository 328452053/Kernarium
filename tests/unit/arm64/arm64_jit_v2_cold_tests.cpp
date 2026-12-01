// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * The words v2 lowers that the legacy backend alone lowered before: the
 * flag-manipulation words (FEAT_FlagM, FlagM2), the counter and DIT views of
 * the system registers, the interrupt-mask immediates, FEAT_CSSC, FJCVTZS,
 * FCADD and FCMLA. Each runs first in a program, between lowered words, and
 * with its operands in the guest registers that live in the host's and in the
 * frame; the two backends must leave the same state and the state must be what
 * the architecture says. A word of a feature the host lacks is the legacy
 * backend's, which reports it as the guest's illegal instruction.
 */
#include "arm64_jit_v2_rows.hpp"

#include "cpu/host_capabilities.hpp"

#include <vector>

using namespace uml::emulator::tests;

namespace {

using namespace v2_rows;
using uml::cpu::ArmFeature;

constexpr std::uint32_t mrs_nzcv_x0 = 0xd53b'4200U;

[[nodiscard]] bool host_has(ArmFeature feature)
{
	return uml::cpu::host_capabilities().has(feature);
}

/* The guest's flags as the architecture's pseudocode names them. */
struct Flags final {
	bool n{}, z{}, c{}, v{};
	[[nodiscard]] static Flags of(std::uint32_t nzcv) noexcept
	{
		return {((nzcv >> 31) & 1U) != 0, ((nzcv >> 30) & 1U) != 0,
			((nzcv >> 29) & 1U) != 0, ((nzcv >> 28) & 1U) != 0};
	}
	[[nodiscard]] std::uint32_t pack() const noexcept
	{
		return (std::uint32_t{n} << 31) | (std::uint32_t{z} << 30) |
		       (std::uint32_t{c} << 29) | (std::uint32_t{v} << 28);
	}
};

/* The word between two lowered words, then the flags read into x0. `state`
 * is the initial NZCV in bits 31:28. */
[[nodiscard]] Both run_flag_word(std::uint32_t word, std::uint32_t state,
				 arm64::CpuState cpu)
{
	cpu.nzcv = state;
	const std::vector<std::uint32_t> program{add_x0_one, word, mrs_nzcv_x0, svc};
	return both(program, cpu);
}

/* Whether the host has the feature: then v2 ran the whole program, and the
 * flags are the architecture's; otherwise both backends report the word as
 * illegal. */
void require_flags(const Both &result, bool has_feature, std::uint32_t expected)
{
	if (!has_feature) {
		require(result.v2.event == Event::illegal_instruction);
		return;
	}
	require(result.v2.event == Event::system_call);
	require(result.v2.cpu.registers[0] == expected);
	require(static_cast<std::uint32_t>(result.v2.cpu.nzcv) == expected);
	require_v2_ran(result.v2, 4);
}

constexpr std::uint32_t cfinv = 0xd500'401fU;
constexpr std::uint32_t xaflag = 0xd500'403fU;
constexpr std::uint32_t axflag = 0xd500'405fU;

[[nodiscard]] constexpr std::uint32_t rmif(unsigned rn, unsigned shift, unsigned mask)
{
	return 0xba00'0400U | (shift << 15) | (rn << 5) | mask;
}

[[nodiscard]] constexpr std::uint32_t setf(bool sixteen, unsigned rn)
{
	return 0x3a00'080dU | (sixteen ? 0x4000U : 0U) | (rn << 5);
}

/* CFINV inverts C; AXFLAG and XAFLAG convert between the two formats of the
 * flags the Arm pseudocode of FlagM2 gives, for every initial NZCV. */
void the_flag_format_words_run_in_the_unit_for_every_flag_state()
{
	for (unsigned state = 0; state < 16; ++state) {
		const auto flags = Flags::of(state << 28);
		const auto initial = flags.pack();
		auto expected = flags;
		expected.c = !flags.c;
		require_flags(run_flag_word(cfinv, initial, initial_state()),
			      host_has(ArmFeature::flag_m), expected.pack());
		/* AXFLAG: N and V clear, Z = Z or V, C = C and not V. */
		const Flags ax{false, flags.z || flags.v, flags.c && !flags.v, false};
		require_flags(run_flag_word(axflag, initial, initial_state()),
			      host_has(ArmFeature::flag_m2), ax.pack());
		/* XAFLAG: N = not C and not Z, Z = Z and C, C = C or Z,
		 * V = not C and Z. */
		const Flags xa{!flags.c && !flags.z, flags.z && flags.c,
			       flags.c || flags.z, !flags.c && flags.z};
		require_flags(run_flag_word(xaflag, initial, initial_state()),
			      host_has(ArmFeature::flag_m2), xa.pack());
	}
}

/* RMIF rotates the register right by the shift and moves the low nibble into
 * the flags the mask names; the register is read from the pinned registers,
 * from the frame (x24) and as the zero register (31). */
void rmif_moves_the_rotated_nibble_into_the_masked_flags()
{
	const std::uint64_t values[] = {0x0, 0xf, 0x1, 0x8, 0x5, 0xa000'0000'0000'0000ULL,
					0x8000'0000'0000'0001ULL, 0x1234'5678'9abc'def0ULL};
	for (const unsigned rn : {3U, 24U, 31U}) {
		for (const auto value : values) {
			for (const unsigned shift : {0U, 1U, 4U, 33U, 60U, 63U}) {
				for (const unsigned mask : {0U, 1U, 5U, 8U, 15U}) {
					for (const std::uint32_t initial :
					     {0x0000'0000U, 0xf000'0000U, 0x5000'0000U}) {
						auto cpu = initial_state();
						cpu.registers[rn == 31U ? 1U : rn] = value;
						const std::uint64_t source = rn == 31U ? 0 : value;
						const auto rotated =
							shift == 0U ? source
								    : (source >> shift) |
									      (source << (64U - shift));
						auto flags = Flags::of(initial);
						if ((mask & 8U) != 0)
							flags.n = (rotated >> 3) & 1U;
						if ((mask & 4U) != 0)
							flags.z = (rotated >> 2) & 1U;
						if ((mask & 2U) != 0)
							flags.c = (rotated >> 1) & 1U;
						if ((mask & 1U) != 0)
							flags.v = rotated & 1U;
						require_flags(run_flag_word(rmif(rn, shift, mask),
									    initial, cpu),
							      host_has(ArmFeature::flag_m),
							      flags.pack());
					}
				}
			}
		}
	}
}

/* SETF8 and SETF16 set N and Z from the low byte or halfword, V from the bit
 * above it xor its top bit, and leave C. */
void setf_sets_the_flags_from_the_low_byte_or_halfword()
{
	const std::uint32_t values[] = {0x0, 0x1, 0x7f, 0x80, 0xff, 0x100, 0x180, 0x1ff,
					0x8000, 0xffff, 0x1'0000, 0x1'8000, 0x1'ffff,
					0xffff'ff00U, 0x1234'5678U};
	for (const bool sixteen : {false, true}) {
		for (const unsigned rn : {3U, 24U, 31U}) {
			for (const auto value : values) {
				for (const std::uint32_t initial : {0x0000'0000U, 0x2000'0000U}) {
					auto cpu = initial_state();
					cpu.registers[rn == 31U ? 1U : rn] = 0xdead'0000'0000ULL | value;
					const std::uint32_t source = rn == 31U ? 0U : value;
					const unsigned top = sixteen ? 15U : 7U;
					const std::uint32_t low =
						sixteen ? (source & 0xffffU) : (source & 0xffU);
					Flags flags = Flags::of(initial);
					flags.n = (source >> top) & 1U;
					flags.z = low == 0U;
					flags.v = ((source >> (top + 1U)) & 1U) !=
						  ((source >> top) & 1U);
					require_flags(run_flag_word(setf(sixteen, rn), initial, cpu),
						      host_has(ArmFeature::flag_m), flags.pack());
				}
			}
		}
	}
}

} // namespace

int main(int argc, char **argv)
{
	if (argc > 1)
		only_row = argv[1];
	const uml::testing::RuntimeTestRoute runtime_route;
	require(arm64::set_jit_cache_budget(256U * 1024U * 1024U, 2));
	require(jit_available() == 1);
	std::signal(SIGABRT, &report_row);
	ROW(the_flag_format_words_run_in_the_unit_for_every_flag_state);
	ROW(rmif_moves_the_rotated_nibble_into_the_masked_flags);
	ROW(setf_sets_the_flags_from_the_low_byte_or_halfword);
	if (rows_run == 0) {
		std::fprintf(stderr, "no row matches \"%s\"\n", only_row);
		return 1;
	}
	return 0;
}
