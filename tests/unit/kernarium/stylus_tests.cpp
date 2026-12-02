// SPDX-License-Identifier: GPL-2.0-or-later

// The runtime's side of the guest's stylus (runtime API 58): whether a boot
// request asks for the device, and how a caller's sample becomes the encoder's
// and so the guest's report.

#include "KernariumStylus.hpp"
#include "named_tests.hpp"
#include "require.hpp"

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <numbers>

namespace {

using namespace kernarium::stylus;
using uml::input::virtio::encodeStylus;
namespace protocol = uml::input::virtio::protocol;
using uml::testing::require;

constexpr double halfPi = std::numbers::pi / 2.0;

/* A request of the current layout that states `stylus`. */
kernarium_runtime_boot request(std::uint32_t stylus)
{
    kernarium_runtime_boot boot {};
    boot.struct_size = static_cast<std::uint32_t>(sizeof(boot));
    boot.stylus = stylus;
    return boot;
}

void aRequestThatStatesNothingGetsNoStylus()
{
    require(!requested(request(0U)));
    /* A zeroed request, as Kernarium makes one, is today's launch. */
    kernarium_runtime_boot zeroed {};
    zeroed.struct_size = static_cast<std::uint32_t>(sizeof(zeroed));
    require(!requested(zeroed));
}

void anyNonzeroWordAsksForTheStylus()
{
    require(requested(request(1U)));
    require(requested(request(2U)));
    require(requested(request(0xffffffffU)));
}

void aRequestThatEndsBeforeTheWordNeverStatesIt()
{
    /* An older application's request is shorter than the word, and the bytes
     * past its struct_size are not its own: whatever they hold is not read. */
    kernarium_runtime_boot boot = request(1U);
    boot.struct_size = static_cast<std::uint32_t>(bootSizeBeforeStylus);
    require(!requested(boot));
    boot.struct_size = static_cast<std::uint32_t>(
        bootSizeBeforeStylus + sizeof(boot.stylus) - 1U);
    require(!requested(boot));
    boot.struct_size = static_cast<std::uint32_t>(
        bootSizeBeforeStylus + sizeof(boot.stylus));
    require(requested(boot));
    /* A request of API 57 ends at the display edges pointer. */
    boot.struct_size = static_cast<std::uint32_t>(
        offsetof(kernarium_runtime_boot, android_display_edges) +
        sizeof(boot.android_display_edges));
    require(!requested(boot));
}

void theWordIsTheLastMemberAndTheApiIsTheOneThatAddedIt()
{
    /* Nothing may follow the word unnoticed: a request that ends before a
     * later field would state it too. */
    require(bootSizeBeforeStylus + sizeof(std::uint32_t) <=
            sizeof(kernarium_runtime_boot));
    require(bootSizeBeforeStylus + sizeof(std::uint32_t) +
                    alignof(kernarium_runtime_boot) >
                sizeof(kernarium_runtime_boot));
    require(KERNARIUM_RUNTIME_API_VERSION >= 58U);
}

/* A sample of the current layout, upright and leaning toward +x. */
kernarium_runtime_stylus_sample sample(std::uint32_t flags)
{
    kernarium_runtime_stylus_sample result {};
    result.struct_size = static_cast<std::uint32_t>(sizeof(result));
    result.flags = flags;
    result.x = 1000.25;
    result.y = 2000.75;
    result.force = 0.5;
    result.altitude = halfPi / 2.0;
    result.azimuth_x = 1.0;
    result.azimuth_y = 0.0;
    result.distance = 0.25;
    return result;
}

void aSamplesFlagsAreTheEncodersBooleans()
{
    const auto bare = sample(0U);
    const auto none = sampleOf(&bare);
    require(none.has_value());
    require(!none->inRange && !none->contact && !none->eraser && !none->button &&
            !none->noForce);
    const auto all = sample(
        KERNARIUM_RUNTIME_STYLUS_IN_RANGE | KERNARIUM_RUNTIME_STYLUS_CONTACT |
        KERNARIUM_RUNTIME_STYLUS_ERASER | KERNARIUM_RUNTIME_STYLUS_BUTTON |
        KERNARIUM_RUNTIME_STYLUS_NO_FORCE);
    const auto converted = sampleOf(&all);
    require(converted.has_value());
    require(converted->inRange && converted->contact && converted->eraser &&
            converted->button && converted->noForce);
    /* Each flag is its own. */
    const std::array<std::uint32_t, 5> flags {
        KERNARIUM_RUNTIME_STYLUS_IN_RANGE, KERNARIUM_RUNTIME_STYLUS_CONTACT,
        KERNARIUM_RUNTIME_STYLUS_ERASER, KERNARIUM_RUNTIME_STYLUS_BUTTON,
        KERNARIUM_RUNTIME_STYLUS_NO_FORCE};
    for (std::size_t index = 0; index < flags.size(); ++index) {
        const auto one = sample(flags[index]);
        const auto got = sampleOf(&one);
        require(got.has_value());
        const std::array<bool, 5> seen {
            got->inRange, got->contact, got->eraser, got->button, got->noForce};
        for (std::size_t other = 0; other < seen.size(); ++other)
            require(seen[other] == (other == index));
    }
    /* Bits the API does not define are not read. */
    const auto stray = sample(0xffffffe0U);
    const auto ignored = sampleOf(&stray);
    require(ignored.has_value());
    require(!ignored->inRange && !ignored->contact && !ignored->eraser &&
            !ignored->button && !ignored->noForce);
}

void theValuesCrossUnchanged()
{
    const auto given = sample(KERNARIUM_RUNTIME_STYLUS_IN_RANGE);
    const auto converted = sampleOf(&given);
    require(converted.has_value());
    require(converted->x == given.x && converted->y == given.y);
    require(converted->force == given.force);
    require(converted->altitude == given.altitude);
    require(converted->azimuthX == given.azimuth_x &&
            converted->azimuthY == given.azimuth_y);
    require(converted->distance == given.distance);
}

void aNullSampleAndASmallOneAreIgnored()
{
    require(!sampleOf(nullptr).has_value());
    auto small = sample(KERNARIUM_RUNTIME_STYLUS_IN_RANGE);
    small.struct_size = static_cast<std::uint32_t>(sizeof(small) - 1U);
    require(!sampleOf(&small).has_value());
    small.struct_size = 0;
    require(!sampleOf(&small).has_value());
    /* A larger one, from a later API, is read as far as this one goes. */
    small.struct_size = static_cast<std::uint32_t>(sizeof(small) + 8U);
    require(sampleOf(&small).has_value());
}

void aSampleBecomesTheGuestsReport()
{
    const auto touching = sample(
        KERNARIUM_RUNTIME_STYLUS_IN_RANGE | KERNARIUM_RUNTIME_STYLUS_CONTACT);
    const auto report = encodeStylus(*sampleOf(&touching));
    require(report.has_value());
    require(report->count == uml::input::virtio::stylusReportSize);
    /* Pen and touch, no button; the position rounded; half force. */
    require(report->events[0].code == protocol::buttonToolPen &&
            report->events[0].value == 1);
    require(report->events[2].code == protocol::buttonTouch &&
            report->events[2].value == 1);
    require(report->events[4].code == protocol::absoluteX &&
            report->events[4].value == 1000);
    require(report->events[5].code == protocol::absoluteY &&
            report->events[5].value == 2001);
    require(report->events[6].code == protocol::absolutePressure &&
            report->events[6].value == 2048);
    /* The same sample without force is the middle of the range. */
    auto unforced = touching;
    unforced.flags |= KERNARIUM_RUNTIME_STYLUS_NO_FORCE;
    unforced.force = std::numeric_limits<double>::quiet_NaN();
    const auto middle = encodeStylus(*sampleOf(&unforced));
    require(middle.has_value() && middle->events[6].value == 2048);
    /* A position that is not finite gives no report. */
    auto lost = touching;
    lost.x = std::numeric_limits<double>::infinity();
    require(!encodeStylus(*sampleOf(&lost)).has_value());
}

} // namespace

int main()
{
    static const std::array<uml::testing::NamedTest, 8> tests {{
        {"a-request-that-states-nothing-gets-no-stylus",
         aRequestThatStatesNothingGetsNoStylus},
        {"any-nonzero-word-asks-for-the-stylus", anyNonzeroWordAsksForTheStylus},
        {"a-request-that-ends-before-the-word-never-states-it",
         aRequestThatEndsBeforeTheWordNeverStatesIt},
        {"the-word-is-the-last-member-and-the-api-is-the-one-that-added-it",
         theWordIsTheLastMemberAndTheApiIsTheOneThatAddedIt},
        {"a-samples-flags-are-the-encoders-booleans",
         aSamplesFlagsAreTheEncodersBooleans},
        {"the-values-cross-unchanged", theValuesCrossUnchanged},
        {"a-null-sample-and-a-small-one-are-ignored",
         aNullSampleAndASmallOneAreIgnored},
        {"a-sample-becomes-the-guests-report", aSampleBecomesTheGuestsReport},
    }};
    return uml::testing::runNamedTests(tests);
}
