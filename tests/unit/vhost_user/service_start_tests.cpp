// SPDX-License-Identifier: GPL-2.0-or-later

#include "held_request_harness.hpp"
#include "in_process_vhost_user_service.hpp"
#include "vhost_user_server_testing.hpp"

#include <array>
#include <chrono>
#include <future>
#include <memory>
#include <poll.h>
#include <string_view>
#include <thread>
#include <unistd.h>

namespace {

using namespace std::chrono_literals;
using uml::gpu::InProcessVhostUserService;
using uml::testing::require;
using uml::testing::requireSyscall;
using uml::virtio::held_request_harness::HoldingDevice;

auto makeDevice() {
    return std::make_unique<HoldingDevice>(HoldingDevice::Options{});
}

void expectReports(int fd) {
    constexpr std::string_view expected = "held service still starting after 30 s\n"
                                          "held service still starting after 60 s\n";
    std::array<char, expected.size()> output{};
    std::size_t received = 0;
    const auto deadline = std::chrono::steady_clock::now() + 5s;
    while (received < output.size()) {
        const auto remaining = std::chrono::ceil<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        require(remaining > 0ms, "startup report deadline expired");
        pollfd readable{fd, POLLIN, 0};
        require(::poll(&readable, 1, static_cast<int>(remaining.count())) == 1,
            "missing startup report");
        const auto count = ::read(fd, output.data() + received, output.size() - received);
        requireSyscall(count > 0, "reading startup reports");
        received += static_cast<std::size_t>(count);
    }
    require(std::string_view(output.data(), output.size()) == expected,
        "startup reports must name the service and each elapsed period");
}

} // namespace

int main() {
    uml::testing::failure_output = stdout;
    int channel[2];
    requireSyscall(::pipe(channel) == 0, "opening stderr capture");
    uml::gpu::UniqueDescriptor readEnd{channel[0]};
    uml::gpu::UniqueDescriptor writeEnd{channel[1]};
    uml::gpu::UniqueDescriptor saved{::dup(STDERR_FILENO)};
    requireSyscall(saved.get() >= 0, "saving stderr");
    requireSyscall(::dup2(writeEnd.get(), STDERR_FILENO) == STDERR_FILENO, "capturing stderr");

    {
        InProcessVhostUserService immediate{"immediate", "uml-start-test", makeDevice};
        pollfd readable{readEnd.get(), POLLIN, 0};
        require(::poll(&readable, 1, 0) == 0, "an immediate start reported a stall");
    }

    uml::gpu::testing::setStartupReportInterval(20ms);
    std::promise<void> release;
    auto released = release.get_future();
    const auto makeHeldDevice = [&] {
        require(released.wait_for(10s) == std::future_status::ready, "service was not released");
        return makeDevice();
    };
    std::thread starter([&] {
        InProcessVhostUserService held{"held", "uml-start-test", makeHeldDevice};
        require(held.takeConnectionDescriptor().get() >= 0, "held service did not start");
    });
    expectReports(readEnd.get());
    release.set_value();
    starter.join();

    requireSyscall(::dup2(saved.get(), STDERR_FILENO) == STDERR_FILENO, "restoring stderr");
}
