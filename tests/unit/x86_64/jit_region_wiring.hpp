// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

/* AddressSanitizer intercepts mlock() and does nothing, so under it the
 * owner's region is never wired. The owner finds that out when it first gives
 * the writable mapping's page-table entries back: it wires the range again,
 * which changes nothing, and stops giving entries back for good (the same
 * state as a kernel that unwires an inaccessible range). A test of the pages
 * an engine gives back therefore asks for none there. */
namespace uml::testing {

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
inline constexpr bool region_pages_can_be_wired = false;
#endif
#endif
#if !defined(__has_feature) || !__has_feature(address_sanitizer)
inline constexpr bool region_pages_can_be_wired = true;
#endif

/* Whether the owner's attempts to give entries back went from `before` to
 * `now` as the process's wiring allows: some where the region is wired, none
 * where it cannot be. */
[[nodiscard]] constexpr bool retirement_follows_the_wire(unsigned before,
	unsigned now) noexcept
{
	return region_pages_can_be_wired ? now > before : now == before;
}

} // namespace uml::testing
