/* SPDX-License-Identifier: GPL-2.0-or-later */
/* The x86-64 guest code sampler (gadgets/guest_sampler.hpp): off unless
 * DARWIN_UML_X86_GUEST_SAMPLES is set, the sample of a known loop with the
 * page it ran from, and the bounds of its tables.
 *
 * usage: x86_64_gadget_sampler_tests off|on|bounded */
#include "cpu/x86_64/code_page_digest.hpp"
#include "cpu/x86_64/cpu_state.hpp"
#include "cpu/x86_64/gadgets/executor.hpp"
#include "cpu/x86_64/gadgets/guest_sampler.hpp"
#include "cpu/x86_64/gadgets/program.hpp"
#include "require.hpp"
#include "scratch_directory.hpp"
#include "wait_until.hpp"
#include "x86_64_flat_memory.hpp"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

#include <unistd.h>

namespace {

using uml::testing::fail;
using uml::testing::require;
namespace x86_64 = uml::cpu::x86_64;
namespace diagnostics = uml::cpu::x86_64::gadgets::diagnostics;
using Memory = uml::test::x86_64_flat_memory::FlatMemory;

constexpr std::uint64_t loop_address = 0x1000;
constexpr std::uint64_t loop_generation = 7;
constexpr std::string_view setting_name = "DARWIN_UML_X86_GUEST_SAMPLES";

/* inc rax; jmp inc: one block of five bytes that ends in an unconditional
 * branch to itself. */
void load_loop(Memory &memory)
{
	memory.load(loop_address, {0x48, 0xff, 0xc0, 0xeb, 0xfb});
}

/* A private directory in the test's scratch directory, removed with it. */
struct Scratch final {
	Scratch() : subdirectory{"x86-sampler-XXXXXX"} {}
	[[nodiscard]] const std::filesystem::path &directory() const noexcept
	{
		return subdirectory.path();
	}
	uml::testing::ScratchSubdirectory subdirectory;
};

/* The lines of the profile, split at tabs, by their first field. */
using Lines = std::multimap<std::string, std::vector<std::string>>;

[[nodiscard]] Lines read_profile(const std::filesystem::path &path,
	std::string &header)
{
	std::ifstream in{path};
	require(in.good(), "the profile was not written");
	Lines lines;
	std::string line;
	while (std::getline(in, line)) {
		if (line.rfind("# x86 guest code samples", 0) == 0)
			header = line;
		if (line.empty() || line.front() == '#')
			continue;
		std::vector<std::string> fields;
		std::stringstream stream{line};
		std::string field;
		while (std::getline(stream, field, '\t'))
			fields.push_back(field);
		lines.emplace(fields.front(),
			std::vector<std::string>(fields.begin() + 1, fields.end()));
	}
	return lines;
}

[[nodiscard]] std::uint64_t number(const std::string &text)
{
	return std::strtoull(text.c_str(), nullptr, 0);
}

[[nodiscard]] std::uint64_t header_value(
	const std::string &header, std::string_view key)
{
	const auto needle = "\t" + std::string{key} + " ";
	const auto at = header.find(needle);
	require(at != std::string::npos, "the header lacks a count");
	return std::strtoull(header.c_str() + at + needle.size(), nullptr, 10);
}

[[nodiscard]] std::uint64_t page_digest_of(Memory &memory, std::uint64_t page)
{
	return x86_64::code_page_digest(
		std::span<const std::byte, x86_64::code_page_size>{
			memory.at(page), x86_64::code_page_size});
}

/* Runs the loop in `chunk`-instruction dispatches until `done` holds or the
 * deadline passes. */
template<typename Done>
void run_loop(x86_64::gadgets::Executor &executor, Memory &memory,
	x86_64::CpuState &cpu, std::chrono::seconds limit, Done done)
{
	const auto deadline = std::chrono::steady_clock::now() + limit;
	while (!done() && std::chrono::steady_clock::now() < deadline) {
		const auto selected = executor.select_program(
			memory, cpu.rip, x86_64::ExecutionMode::long64);
		require(selected.status == x86_64::gadgets::BuildStatus::built &&
			selected.program != nullptr, "the loop did not build");
		const auto result = x86_64::gadgets::execute(
			*selected.program, cpu, memory, executor, 2'000'000);
		require(result.event == uml::cpu::EngineEvent::continued,
			"the loop left unexpectedly");
	}
}

void digest_is_zlibs_pair_of_crcs()
{
	/* The check value of CRC-32, and two pages whose digests
	 * tests/tooling's symbolizer test pins to zlib's. */
	const std::array<std::byte, 9> check{std::byte{'1'}, std::byte{'2'},
		std::byte{'3'}, std::byte{'4'}, std::byte{'5'}, std::byte{'6'},
		std::byte{'7'}, std::byte{'8'}, std::byte{'9'}};
	require(x86_64::detail::crc32(0, check) == 0xcbf4'3926U,
		"CRC-32 of the check string");
	std::array<std::byte, x86_64::code_page_size> page{};
	require(x86_64::code_page_digest(page) == 0x1ac8'f8aa'c71c'0011ULL,
		"digest of a zero page");
	for (std::size_t index = 0; index < page.size(); ++index)
		page[index] = static_cast<std::byte>(index & 0xffU);
	require(x86_64::code_page_digest(page) == 0x7f45'd839'a291'2082ULL,
		"digest of the byte ramp");
}

void setting_names_a_path_and_a_rate()
{
	require(!diagnostics::sampler_options_from_setting(nullptr),
		"no setting is off");
	require(!diagnostics::sampler_options_from_setting(""),
		"an empty setting is off");
	require(!diagnostics::sampler_options_from_setting(":5"),
		"a rate alone names no path");
	auto plain = diagnostics::sampler_options_from_setting("/p/profile");
	require(plain && plain->path == "/p/profile" && plain->hz == 1000,
		"a path takes the default rate");
	auto rated = diagnostics::sampler_options_from_setting("/p/profile:250");
	require(rated && rated->path == "/p/profile" && rated->hz == 250,
		"PATH:HZ names both");
	auto colon = diagnostics::sampler_options_from_setting("/p:q/profile");
	require(colon && colon->path == "/p:q/profile" && colon->hz == 1000,
		"a colon that is not followed by a rate belongs to the path");
}

void tables_are_bounded()
{
	Scratch scratch;
	diagnostics::SamplerOptions options;
	options.path = (scratch.directory() / "profile.tsv").string();
	options.thread = false;
	options.block_capacity = 3;
	options.page_capacity = 2;
	options.code_capacity = 2;
	diagnostics::GuestSampler sampler{options};

	/* Five distinct blocks into a table of three: two are dropped, and a
	 * block the table holds still counts. */
	for (std::uint64_t index = 0; index < 5; ++index)
		sampler.record({1, 0x1000 + index * 16, 0x1004 + index * 16, 9,
			x86_64::ExecutionMode::long64});
	sampler.record({1, 0x1000, 0x1004, 9, x86_64::ExecutionMode::long64});
	auto statistics = sampler.statistics();
	require(statistics.dropped_blocks == 2, "two blocks did not fit");

	/* Three pages with different content into room for two pages and two
	 * contents. */
	Memory memory{16384};
	for (std::uint64_t page = 0; page < 3; ++page)
		memory.load(page * 0x1000, {0x90, static_cast<std::uint8_t>(page + 1)});
	for (std::uint64_t page = 0; page < 3; ++page)
		sampler.translated({1, page * 0x1000, 2}, memory, nullptr);
	statistics = sampler.statistics();
	require(statistics.translations == 3, "three translations were told");
	require(statistics.dropped_pages == 1, "the third page did not fit");
	require(statistics.dropped_code == 1, "the third content did not fit");

	/* A pass with no carrier is a pass and nothing more. */
	sampler.pass();
	require(sampler.statistics().passes == 1 && sampler.statistics().samples == 0,
		"an empty pass counts itself");

	sampler.dump();
	std::string header;
	const auto lines = read_profile(options.path, header);
	require(lines.count("block") == 3, "three blocks were kept");
	for (const auto &[kind, fields] : lines)
		if (kind == "block" && number(fields[2]) == 0x1000)
			require(number(fields[0]) == 2, "a held block counts again");
	require(header_value(header, "dropped blocks") == 2 &&
		header_value(header, "dropped pages") == 1 &&
		header_value(header, "dropped code") == 1,
		"the header says what was refused");
}

void off_by_default()
{
	unsetenv(std::string{setting_name}.c_str());
	require(diagnostics::global_sampler() == nullptr,
		"no setting, no sampler");
	require(diagnostics::guest_sampling_register() == nullptr,
		"an executor gets no slot");
	Memory memory;
	load_loop(memory);
	x86_64::CpuState cpu;
	cpu.rip = loop_address;
	{
		x86_64::gadgets::Executor executor;
		executor.prepare(memory, loop_generation);
		std::uint64_t spins = 0;
		run_loop(executor, memory, cpu, std::chrono::seconds{10},
			[&] { return ++spins > 3; });
	}
	require(cpu.registers[0] > 0, "the loop ran without a sampler");
}

void samples_a_known_loop()
{
	Scratch scratch;
	const auto path = scratch.directory() / "profile.tsv";
	const auto setting = path.string() + ":2000";
	require(setenv(std::string{setting_name}.c_str(), setting.c_str(), 1) == 0,
		"cannot set the sampling variable");
	require(diagnostics::global_sampler() != nullptr, "the sampler is on");
	Memory memory;
	load_loop(memory);
	x86_64::CpuState cpu;
	cpu.rip = loop_address;
	{
		x86_64::gadgets::Executor executor;
		executor.prepare(memory, loop_generation);
		/* Until the sampler has seen the loop, with a deadline: a host too
		 * busy to run its thread fails here rather than hangs. */
		run_loop(executor, memory, cpu, std::chrono::seconds{30}, [] {
			return diagnostics::global_sampler()->statistics().guest >= 20;
		});
		require(diagnostics::global_sampler()->statistics().guest >= 20,
			"the sampler took no samples of the loop");
	}
	/* The executor's departure was the last, which writes the profile. */
	std::string header;
	const auto lines = read_profile(path, header);
	require(header_value(header, "guest") >= 20, "the header counts samples");
	require(header_value(header, "dropped blocks") == 0 &&
		header_value(header, "dropped pages") == 0 &&
		header_value(header, "dropped code") == 0, "nothing was dropped");

	const auto expected = page_digest_of(memory, loop_address);
	std::uint64_t loop_samples = 0;
	std::uint64_t all_samples = 0;
	for (const auto &[kind, fields] : lines) {
		if (kind != "block")
			continue;
		all_samples += number(fields[0]);
		/* count generation begin end mode thread digest */
		require(number(fields[1]) == loop_generation,
			"every block belongs to the address space the loop ran in");
		if (number(fields[2]) != loop_address)
			continue;
		require(number(fields[3]) == loop_address + 5, "the block's end");
		require(fields[4] == "long64", "the block's mode");
		require(number(fields[6]) == expected,
			"the block names its page's content");
		loop_samples += number(fields[0]);
	}
	require(loop_samples * 10 >= all_samples * 9 && loop_samples >= 15,
		"nearly every sample is in the loop's block");

	bool page_found = false;
	for (const auto &[kind, fields] : lines)
		if (kind == "page" && number(fields[0]) == loop_generation &&
		    number(fields[1]) == loop_address) {
			page_found = true;
			require(number(fields[2]) == expected, "the page's digest");
			require(fields[3] == "rwx", "the flat memory writes");
			require(number(fields[5]) <= loop_address &&
				number(fields[6]) >= loop_address + 0x1000,
				"the run holds the page");
		}
	require(page_found, "the page the loop ran from is described");

	bool code_found = false;
	for (const auto &[kind, fields] : lines)
		if (kind == "code" && number(fields[0]) == expected) {
			code_found = true;
			require(fields[1] == "0-5",
				"the executed bytes of the page are the loop's five");
		}
	require(code_found, "the page's executed ranges are recorded");

	bool gadget_found = false;
	for (const auto &[kind, fields] : lines)
		gadget_found = gadget_found || kind == "gadget";
	require(gadget_found, "the samples are told by gadget too");
}

} // namespace

int main(int argc, char **argv)
{
	if (argc != 2)
		fail("usage: x86_64_gadget_sampler_tests off|on|bounded");
	const std::string_view mode = argv[1];
	if (mode == "off") {
		off_by_default();
	} else if (mode == "on") {
		samples_a_known_loop();
	} else if (mode == "bounded") {
		digest_is_zlibs_pair_of_crcs();
		setting_names_a_path_and_a_rate();
		tables_are_bounded();
	} else {
		fail("unknown mode");
	}
	std::puts("x86-64 guest sampler tests passed");
	return 0;
}
