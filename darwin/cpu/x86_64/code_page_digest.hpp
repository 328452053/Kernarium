// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>

/*
 * The content identity of one 4 KiB guest page, as the x86-64 profiling tools
 * name code: what the host can say about a page without a path. Two CRC-32
 * (IEEE, as zlib's crc32) of the page's bytes, the second started from
 * 0x9e3779b9, joined as (second << 32) | first; the digest is never 0.
 * tests/perf/symbolize_x86_guest_samples.py computes the same value for
 * every executable page of the files it indexes, which is how a sampled page
 * finds its file. Both engines share this header (uml_x86_64_target).
 */
namespace uml::cpu::x86_64 {

inline constexpr std::size_t code_page_size = 4096;

namespace detail {

[[nodiscard]] constexpr std::array<std::uint32_t, 256> crc32_table() noexcept
{
	std::array<std::uint32_t, 256> table{};
	for (std::uint32_t index = 0; index < 256; ++index) {
		auto value = index;
		for (int bit = 0; bit < 8; ++bit)
			value = (value & 1U) != 0 ? 0xedb8'8320U ^ (value >> 1U) :
				value >> 1U;
		table[index] = value;
	}
	return table;
}

inline constexpr auto crc32_lookup = crc32_table();

/* zlib's crc32(data, previous): `previous` is a finished CRC. */
[[nodiscard]] constexpr std::uint32_t crc32(std::uint32_t previous,
	std::span<const std::byte> data) noexcept
{
	auto crc = ~previous;
	for (const auto byte : data)
		crc = crc32_lookup[(crc ^ std::to_integer<std::uint32_t>(byte)) &
			0xffU] ^ (crc >> 8U);
	return ~crc;
}

} // namespace detail

[[nodiscard]] constexpr std::uint64_t code_page_digest(
	std::span<const std::byte, code_page_size> page) noexcept
{
	const auto low = detail::crc32(0, page);
	const auto high = detail::crc32(0x9e37'79b9U, page);
	const auto digest = (std::uint64_t{high} << 32U) | low;
	return digest != 0 ? digest : 1;
}

} // namespace uml::cpu::x86_64
