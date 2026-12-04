// SPDX-License-Identifier: GPL-2.0-or-later

// A guest does not hold an application to the instance version it created:
// the Venus driver lets the application enable the features of a newer core
// version that the device supports, and forwards the commands they bring. An
// application that creates a 1.1 instance, enables synchronization2 through
// VkPhysicalDeviceVulkan13Features and calls vkQueueSubmit2 sends a command
// that the renderer used to hold as missing, because it created the host
// instance at the application's version and gated the host's core commands by
// it; a missing command ends the guest's context.
//
// The renderer creates the host instance at the version the host library
// supports. Each row brings a context up with an instance of the version it
// names, a device with one queue that enables synchronization2 the way it
// names, and a command buffer with no command, and submits the buffer with
// vkQueueSubmit2:
//
//  - on a 1.1 and on a 1.2 instance, the feature enabled through the Vulkan 1.3
//    feature structure: the submit is answered with VK_SUCCESS, and the context
//    stays live;
//  - on a 1.3 instance, the same (the control that worked before); and
//  - on a 1.1 instance, the feature enabled through VK_KHR_synchronization2 and
//    its feature structure, whose vkQueueSubmit2KHR is the same Venus command
//    (the other control that worked before).
//
// What the guest reads of the versions does not follow the version of the host
// instance: vkEnumerateInstanceVersion and the physical device's apiVersion
// answer the same for an instance created at 1.1 as for one created at 1.3.
//
// The test drives the real vkr renderer in-process against the real host Vulkan
// driver and submits hand-encoded Venus command streams, in the style of
// venus_bind_failure_tests.cpp. It is skipped (status 77) when the host device
// does not offer synchronization2.

#include "require.hpp"
#include "venus_row_runner.hpp"

#include <cstdint>
#include <cstdio>
#include <cstring>

namespace {

using uml::testing::require;

using namespace uml::gpu::testing::venus;

// The object ids the guest assigns.
enum Id : std::uint64_t {
    instanceId = 1, physDevId = 2, deviceId = 3, queueId = 4, poolId = 50,
    cmdBufId = 60,
};

// VK_STRUCTURE_TYPE_DEVICE_QUEUE_TIMELINE_INFO_MESA, a structure of the Venus
// protocol that the Vulkan headers do not have, and a timeline of the queue
// that the renderer requires of a queue the guest retrieves.
constexpr std::uint32_t queueTimelineInfoType = 1000384005;
constexpr std::uint32_t queueRing = 1;

constexpr std::uint32_t skippedExitCode = 77;

// How the application turns synchronization2 on.
enum class Route {
    coreFeature,   // VkPhysicalDeviceVulkan13Features, as an application of core 1.3 does
    extension,     // VK_KHR_synchronization2 and its feature structure
};

[[nodiscard]] DeviceExtras extrasFor(Route route)
{
    DeviceExtras extras;
    if (route == Route::coreFeature) {
        extras.vulkan13Synchronization2 = true;
    } else {
        extras.extensions = {VK_KHR_SYNCHRONIZATION_2_EXTENSION_NAME};
        extras.features = {VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES};
    }
    return extras;
}

// The queue the guest retrieves, and a command buffer with nothing recorded.
void encodeQueueAndCommandBuffer(Stream& s)
{
    s.command(getDeviceQueue2);
    s.u64(deviceId);
    s.ptr(true);
    s.u32(VK_STRUCTURE_TYPE_DEVICE_QUEUE_INFO_2);
    s.ptr(true); s.u32(queueTimelineInfoType); s.ptr(false); s.u32(queueRing);
    s.u32(0); s.u32(0); s.u32(0);   // flags, queue family, queue index
    s.ptr(true); s.u64(queueId);

    s.command(createCommandPool);
    s.u64(deviceId);
    s.ptr(true);
    s.u32(VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO); s.u64(0);
    s.u32(0); s.u32(0);
    s.ptr(false);
    s.ptr(true); s.u64(poolId);

    s.command(allocateCommandBuffers);
    s.u64(deviceId);
    s.ptr(true);
    s.u32(VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO); s.u64(0);
    s.u64(poolId); s.u32(VK_COMMAND_BUFFER_LEVEL_PRIMARY); s.u32(1);
    s.arraySize(1); s.u64(cmdBufId);

    s.command(beginCommandBuffer);
    s.u64(cmdBufId);
    s.ptr(true);
    s.u32(VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO); s.u64(0);
    s.u32(0); s.ptr(false);

    s.command(endCommandBuffer);
    s.u64(cmdBufId);
}

// vkQueueSubmit2 of one submission of the one command buffer, with no
// semaphore and no fence, asking for the reply.
void encodeSubmit2(Stream& s)
{
    s.command(queueSubmit2, true);
    s.u64(queueId);
    s.u32(1);                               // submitCount
    s.arraySize(1);
    s.u32(VK_STRUCTURE_TYPE_SUBMIT_INFO_2); s.ptr(false);
    s.u32(0);                               // flags
    s.u32(0); s.arraySize(0);               // wait semaphores
    s.u32(1); s.arraySize(1);               // command buffers
    s.u32(VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO); s.ptr(false);
    s.u64(cmdBufId); s.u32(0);              // the buffer, deviceMask
    s.u32(0); s.arraySize(0);               // signal semaphores
    s.u64(0);                               // fence
}

enum class Outcome {
    passed,
    failed,
    deviceRefused,   // the host device does not offer what the row enables
};

struct Case {
    const char* name;
    std::uint32_t instanceVersion;
    Route route;
};

// Brings a context up with an instance at the row's version, a device that
// enables synchronization2 the row's way, and a command buffer; submits the
// buffer; and returns whether the submit was answered and the context stayed
// live.
[[nodiscard]] Outcome runCase(std::uint32_t ctxId, const Case& row)
{
    Session session(ctxId, [&](Stream& s) {
        encodeInstance(s, row.instanceVersion, instanceId, physDevId);
    });

    Stream device;
    encodeCreateDevice(device, physDevId, deviceId, extrasFor(row.route), true);
    const Answer created = session.ask(device);
    if (!created.submitted || created.command != createDevice
        || created.result != VK_SUCCESS) {
        std::fprintf(stderr, "  the device was refused: submitted=%d result=%d\n",
            created.submitted ? 1 : 0, created.result);
        return Outcome::deviceRefused;
    }

    Stream prepare;
    encodeQueueAndCommandBuffer(prepare);
    if (!session.send(prepare)) {
        std::fprintf(stderr, "  the context was lost preparing the queue and the buffer\n");
        return Outcome::failed;
    }

    Stream submit;
    encodeSubmit2(submit);
    const Answer answer = session.ask(submit);
    std::fprintf(stderr, "  vkQueueSubmit2: submitted=%d command=%d result=%d\n",
        answer.submitted ? 1 : 0, answer.command, answer.result);
    if (!answer.submitted) {
        std::fprintf(stderr, "  the renderer lost the context at vkQueueSubmit2\n");
        return Outcome::failed;
    }
    return answer.command == static_cast<std::int32_t>(queueSubmit2)
            && answer.result == VK_SUCCESS
        ? Outcome::passed
        : Outcome::failed;
}

constexpr Case cases[] = {
    // The defect: the feature of core 1.3 on an instance of an earlier version.
    {"core-feature-on-1-1-instance", VK_API_VERSION_1_1, Route::coreFeature},
    {"core-feature-on-1-2-instance", VK_API_VERSION_1_2, Route::coreFeature},
    // Controls that worked before: the host instance was at the version the
    // command needs.
    {"core-feature-on-1-3-instance", VK_API_VERSION_1_3, Route::coreFeature},
    {"extension-on-1-1-instance", VK_API_VERSION_1_1, Route::extension},
};

// What a guest reads of the versions, before it creates a device.
struct Versions {
    std::uint32_t instance = 0;   // vkEnumerateInstanceVersion
    std::uint32_t device = 0;     // the physical device's apiVersion
};

// A context with an instance created at instanceVersion, and what its guest
// reads of the versions.
[[nodiscard]] Versions readVersions(std::uint32_t ctxId, std::uint32_t instanceVersion)
{
    Session session(ctxId, [&](Stream& s) {
        encodeInstance(s, instanceVersion, instanceId, physDevId);
    });

    // The reply to vkEnumerateInstanceVersion: command type, VkResult, the
    // pointer to the version, the version.
    Stream instanceQuery;
    instanceQuery.command(enumerateInstanceVersion, true);
    instanceQuery.ptr(true);
    const Answer instanceAnswer = session.ask(instanceQuery);
    require(instanceAnswer.submitted && instanceAnswer.result == VK_SUCCESS,
        "vkEnumerateInstanceVersion was not answered");

    // The reply to vkGetPhysicalDeviceProperties: command type, the pointer to
    // the properties, and the properties, which start with apiVersion.
    Stream deviceQuery;
    deviceQuery.command(getPhysicalDeviceProperties, true);
    deviceQuery.u64(physDevId);
    deviceQuery.ptr(true);
    const Answer deviceAnswer = session.ask(deviceQuery);
    require(deviceAnswer.submitted, "vkGetPhysicalDeviceProperties was not answered");

    Versions versions;
    std::memcpy(&versions.instance, instanceAnswer.raw.data() + 16, sizeof(std::uint32_t));
    std::memcpy(&versions.device, deviceAnswer.raw.data() + 12, sizeof(std::uint32_t));
    return versions;
}

[[nodiscard]] bool plausible(const Versions& versions)
{
    return VK_API_VERSION_MAJOR(versions.instance) == 1
        && VK_API_VERSION_MINOR(versions.instance) >= 1
        && VK_API_VERSION_MAJOR(versions.device) == 1
        && VK_API_VERSION_MINOR(versions.device) >= 1
        && VK_API_VERSION_MINOR(versions.device) <= 4;
}

} // namespace

// With no argument every row runs; with a row's name, that row alone, and
// with "versions", the row for what the guest reads.
int main(int argc, char** argv)
{
    const vkr_renderer_callbacks callbacks {
        .debug_logger = logRenderer,
        .retire_fence = retireFence,
        .context_fatal = contextFatal,
    };
    require(vkr_renderer_init(
                vkrRendererThreadSync | vkrRendererAsyncFenceCb, &callbacks),
        "the Venus renderer could not be initialised");

    std::uint32_t ctxId = 1;
    std::uint32_t failures = 0;
    bool ran = false;

    // The control that tells whether the host can run the other rows at all.
    {
        const Case control {"synchronization2-device", VK_API_VERSION_1_3, Route::coreFeature};
        std::fprintf(stderr, "row: %s (the control for the host)\n", control.name);
        if (runCase(ctxId++, control) == Outcome::deviceRefused) {
            std::fprintf(stderr,
                "the host device does not offer synchronization2; skipping\n");
            vkr_renderer_fini();
            return skippedExitCode;
        }
    }

    for (const Case& row : cases) {
        if (argc > 1 && std::strcmp(argv[1], row.name) != 0)
            continue;
        ran = true;
        std::fprintf(stderr, "row: %s\n", row.name);
        const Outcome outcome = runCase(ctxId++, row);
        require(outcome != Outcome::deviceRefused,
            "the host refused a device the control row brought up");
        std::fprintf(stderr, "  %s\n", outcome == Outcome::passed ? "passed" : "FAILED");
        if (outcome != Outcome::passed)
            ++failures;
    }

    if (argc <= 1 || std::strcmp(argv[1], "versions") == 0) {
        ran = true;
        std::fprintf(stderr, "row: versions\n");
        const Versions fromOld = readVersions(ctxId++, VK_API_VERSION_1_1);
        const Versions fromNew = readVersions(ctxId++, VK_API_VERSION_1_3);
        std::fprintf(stderr,
            "  guest reads, instance created at 1.1: instance %u.%u device %u.%u\n",
            VK_API_VERSION_MAJOR(fromOld.instance), VK_API_VERSION_MINOR(fromOld.instance),
            VK_API_VERSION_MAJOR(fromOld.device), VK_API_VERSION_MINOR(fromOld.device));
        std::fprintf(stderr,
            "  guest reads, instance created at 1.3: instance %u.%u device %u.%u\n",
            VK_API_VERSION_MAJOR(fromNew.instance), VK_API_VERSION_MINOR(fromNew.instance),
            VK_API_VERSION_MAJOR(fromNew.device), VK_API_VERSION_MINOR(fromNew.device));
        const bool same = fromOld.instance == fromNew.instance
            && fromOld.device == fromNew.device;
        const bool sane = plausible(fromOld) && plausible(fromNew);
        std::fprintf(stderr, "  %s\n", same && sane ? "passed" : "FAILED");
        if (!same || !sane)
            ++failures;
    }

    require(ran, "no row has the name given");
    vkr_renderer_fini();
    require(failures == 0, "a core command that the host supports was refused, or "
        "the versions a guest reads depend on the instance it created");
    return 0;
}
