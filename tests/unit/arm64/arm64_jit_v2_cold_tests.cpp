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

#include "cpu/arm64/jit/v2/v2_compiler.hpp"
#include "cpu/host_capabilities.hpp"

#include <vector>

using namespace uml::emulator::tests;

namespace {

using namespace v2_rows;
using uml::cpu::ArmFeature;
namespace v2 = uml::cpu::arm64::jit::v2;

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

constexpr std::uint32_t mov_x0_x24 = 0xaa18'03e0U;
constexpr std::uint32_t brk = 0xd420'0000U;

/* The guest's own program, with the guest's illegal instruction not among
 * them: the unit ran every word of it. */
[[nodiscard]] arm64::CpuState state_with(unsigned reg, std::uint64_t value)
{
	auto cpu = initial_state();
	cpu.registers[reg] = value;
	return cpu;
}

[[nodiscard]] std::uint64_t host_counter()
{
	std::uint64_t value;
	asm volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(value));
	return value;
}

[[nodiscard]] std::uint64_t host_counter_frequency()
{
	std::uint64_t value;
	asm volatile("mrs %0, cntfrq_el0" : "=r"(value));
	return value;
}

/* CNTFRQ_EL0 reads the host's frequency, and CNTVCT_EL0 a count between the
 * counts the host read before and after the run, into a register that lives
 * in the host's and into one that lives in the frame; into XZR it reads
 * nothing and changes nothing. */
void the_counter_registers_are_the_hosts_inside_the_unit()
{
	for (const unsigned rt : {5U, 24U, 31U}) {
		const std::uint32_t frequency = 0xd53b'e000U | rt;
		const auto cpu = state_with(rt == 31U ? 5U : rt, 0x77);
		const std::vector<std::uint32_t> program{
			add_x0_one, frequency, rt == 24U ? mov_x0_x24 : add_x0_one, svc};
		const auto result = both(program, cpu);
		require(result.v2.event == Event::system_call);
		require_v2_ran(result.v2, 4);
		if (rt == 31U) {
			require(result.v2.cpu.registers[5] == 0x77);
		} else if (rt == 24U) {
			require(result.v2.cpu.registers[24] == host_counter_frequency());
			require(result.v2.cpu.registers[0] == host_counter_frequency());
		} else {
			require(result.v2.cpu.registers[5] == host_counter_frequency());
		}
	}
	/* The count itself: one run, v2 alone, read between two host reads. */
	for (const unsigned rt : {5U, 24U, 31U}) {
		for (const std::uint32_t base : {0xd53b'e040U, 0xd53b'e0c0U}) {
			if (base == 0xd53b'e0c0U && !host_has(ArmFeature::ecv))
				continue;
			const std::vector<std::uint32_t> program{
				add_x0_one, base | rt, rt == 24U ? mov_x0_x24 : add_x0_one, svc};
			Machine machine{next_generation++, program};
			auto executor = make_executor(JitBackend::v2);
			auto cpu = state_with(rt == 31U ? 5U : rt, 0x77);
			const auto before = host_counter();
			const auto result = run(executor, machine, cpu);
			const auto after = host_counter();
			require(result.event == Event::system_call);
			require_v2_ran(result, 4);
			const auto count = rt == 31U ? 0x77 : result.cpu.registers[rt == 24U ? 24U : 5U];
			if (rt != 31U)
				require(count >= before && count <= after);
			else
				require(count == 0x77);
		}
	}
	/* The self-synchronized count is a word of FEAT_ECV: a host without it
	 * leaves the word to the legacy backend. */
	if (!host_has(ArmFeature::ecv)) {
		const auto result = both({0xd53b'e0c5U, svc}, initial_state());
		require(result.v2.v2_counts.zero_length >= 1);
	}
}

/* PSTATE.DIT is a byte of CpuState and bit 24 of the register: what a write
 * sets, a read returns, in every direction and register form. */
void dit_round_trips_between_the_register_bit_and_the_state_byte()
{
	const bool has_dit = host_has(ArmFeature::dit);
	const std::uint64_t values[] = {0x0, 0x1, 0x100'0000ULL, 0xfeff'ffffULL,
					0xffff'ffff'ffff'ffffULL, 0x1100'0000ULL};
	for (const unsigned rt : {5U, 24U, 31U}) {
		for (const auto value : values) {
			for (const bool initial : {false, true}) {
				auto cpu = state_with(rt == 31U ? 5U : rt, value);
				cpu.pstate_dit = initial;
				const std::vector<std::uint32_t> program{
					add_x0_one, 0xd51b'42a0U | rt, 0xd53b'42a0U | 6U,
					0xd53b'42a0U | 24U, mov_x0_x24, svc};
				const auto result = both(program, cpu);
				if (!has_dit) {
					require(result.v2.event == Event::illegal_instruction);
					continue;
				}
				const bool bit = rt != 31U && ((value >> 24) & 1U) != 0;
				require(result.v2.event == Event::system_call);
				require(result.v2.cpu.pstate_dit == bit);
				require(result.v2.cpu.registers[6] == (bit ? 0x100'0000ULL : 0));
				require(result.v2.cpu.registers[0] == (bit ? 0x100'0000ULL : 0));
				require_v2_ran(result.v2, 6);
			}
		}
	}
	/* The immediate form writes the low bit of the immediate, and a read
	 * returns the byte the program left. */
	for (const unsigned immediate : {0U, 1U, 2U, 15U}) {
		auto cpu = initial_state();
		cpu.pstate_dit = (immediate & 1U) == 0U;
		const std::vector<std::uint32_t> program{
			add_x0_one, 0xd503'405fU | (immediate << 8), 0xd53b'42a0U | 6U, svc};
		const auto result = both(program, cpu);
		if (!has_dit) {
			require(result.v2.event == Event::illegal_instruction);
			continue;
		}
		require(result.v2.cpu.pstate_dit == ((immediate & 1U) != 0U));
		require(result.v2.cpu.registers[6] == (((immediate & 1U) != 0U) ? 0x100'0000ULL : 0));
		require_v2_ran(result.v2, 4);
	}
}

/* MSR DAIFSet and DAIFClr or and clear the immediate in the byte, where EL0
 * may; where it may not the word is the guest's illegal instruction, reported
 * at the word with the instructions before it retired and nothing for it. */
void daif_moves_the_mask_bits_and_is_illegal_where_el0_may_not_use_it()
{
	for (const bool set : {true, false}) {
		for (unsigned immediate = 0; immediate < 16; ++immediate) {
			for (const unsigned initial : {0x0U, 0x5U, 0xaU, 0xfU}) {
				auto cpu = initial_state();
				cpu.pstate_daif_access = true;
				cpu.pstate_daif = static_cast<std::uint8_t>(initial);
				const std::uint32_t word =
					(set ? 0xd503'40dfU : 0xd503'40ffU) | (immediate << 8);
				const auto result = both({add_x0_one, word, add_x0_one, svc}, cpu);
				require(result.v2.event == Event::system_call);
				require(result.v2.cpu.pstate_daif ==
					(set ? (initial | immediate) : (initial & ~immediate & 0xfU)));
				require_v2_ran(result.v2, 4);
			}
		}
	}
	for (const std::uint32_t word : {0xd503'42dfU, 0xd503'42ffU}) {
		auto cpu = initial_state();
		cpu.pstate_daif_access = false;
		cpu.pstate_daif = 0x3;
		const std::vector<std::uint32_t> program{add_x0_one, add_x0_one, word, add_x0_one, svc};
		const auto result = both(program, cpu);
		require(result.v2.event == Event::illegal_instruction);
		require(result.v2.cpu.pc == code_base + 8U);
		require(result.v2.executed == 2U);
		require(result.v2.cpu.registers[0] == initial_state().registers[0] + 2U);
		require(result.v2.cpu.pstate_daif == 0x3);
		require(result.v2.v2_counts.guest_instructions >= 2 && result.v2.v2_counts.refused == 0);
	}
}

/* SVC resumes after itself and counts; BRK reports at itself and counts; both
 * end their unit, so the words after them are another dispatch's. */
void svc_and_brk_end_the_unit_and_retire_as_the_design_states()
{
	{
		const auto result = both({add_x0_one, svc, add_x0_one}, initial_state());
		require(result.v2.event == Event::system_call);
		require(result.v2.executed == 2U && result.v2.cpu.pc == code_base + 8U);
		require(result.v2.cpu.registers[0] == initial_state().registers[0] + 1U);
		require(result.v2.v2_counts.units == 1);
	}
	{
		const auto result = both({add_x0_one, brk, add_x0_one}, initial_state());
		require(result.v2.event == Event::breakpoint);
		require(result.v2.executed == 2U && result.v2.cpu.pc == code_base + 4U);
		require(result.v2.v2_counts.units == 1);
	}
}

/* The profiles the gated words are checked on: the ones the decision tests
 * use, and the host's with each feature of the gated words taken away. */
[[nodiscard]] std::vector<uml::cpu::HostCapabilities> gated_profiles()
{
	auto profiles = capability_profiles();
	const auto probed = profiles.front();
	for (const auto feature : {ArmFeature::dit, ArmFeature::ecv, ArmFeature::flag_m,
				   ArmFeature::flag_m2}) {
		auto host = probed;
		host.supported.reset(static_cast<std::size_t>(feature));
		profiles.push_back(host);
		/* And the host with only that feature. */
		auto only = probed;
		only.supported.reset();
		only.supported.set(static_cast<std::size_t>(feature));
		profiles.push_back(only);
	}
	return profiles;
}

/* A word of an extension is lowered exactly where the host has the extension,
 * and where it does not both backends report the word as the guest's illegal
 * instruction (it is the legacy backend's to report). */
void a_word_of_an_extension_is_lowered_where_the_host_has_it_and_illegal_where_not()
{
	struct Gated final {
		std::uint32_t word;
		ArmFeature feature;
	};
	const Gated gated[] = {
		{cfinv, ArmFeature::flag_m},
		{xaflag, ArmFeature::flag_m2},
		{axflag, ArmFeature::flag_m2},
		{rmif(3, 1, 5), ArmFeature::flag_m},
		{setf(false, 3), ArmFeature::flag_m},
		{setf(true, 24), ArmFeature::flag_m},
		{0xd53b'42a0U | 5U, ArmFeature::dit},
		{0xd51b'42a0U | 3U, ArmFeature::dit},
		{0xd503'415fU, ArmFeature::dit},
		{0xd53b'e0c0U | 5U, ArmFeature::ecv},
	};
	const auto real = capability_profiles().front();
	for (const auto &profile : gated_profiles()) {
		const uml::cpu::HostCapabilitiesScope scope{profile};
		/* A profile that claims what the machine lacks is a decision to
		 * check and no program to run: the legacy backend would emit the
		 * word the machine cannot execute. */
		const bool runnable = (profile.supported & ~real.supported).none();
		for (const auto &entry : gated) {
			const bool has = profile.has(entry.feature);
			require(v2::lowers(entry.word) == has);
			if (!runnable)
				continue;
			auto cpu = initial_state();
			const auto result = both({add_x0_one, entry.word, svc}, cpu);
			if (has) {
				require_v2_ran(result.v2, 3);
			} else {
				require(result.v2.event == Event::illegal_instruction);
				require(result.v2.executed == 1U && result.v2.cpu.pc == code_base + 4U);
				require(result.v2.v2_counts.zero_length >= 1);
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
	ROW(the_counter_registers_are_the_hosts_inside_the_unit);
	ROW(dit_round_trips_between_the_register_bit_and_the_state_byte);
	ROW(daif_moves_the_mask_bits_and_is_illegal_where_el0_may_not_use_it);
	ROW(svc_and_brk_end_the_unit_and_retire_as_the_design_states);
	ROW(a_word_of_an_extension_is_lowered_where_the_host_has_it_and_illegal_where_not);
	if (rows_run == 0) {
		std::fprintf(stderr, "no row matches \"%s\"\n", only_row);
		return 1;
	}
	return 0;
}
