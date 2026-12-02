// SPDX-License-Identifier: Apache-2.0

#include "frame.hpp"

#include <android-base/unique_fd.h>
#include <cutils/sockets.h>
#include <selinux/selinux.h>

#include <sys/socket.h>
#include <linux/vm_sockets.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <string_view>
#include <utility>

namespace {

using android::base::unique_fd;
using kernarium::relay::Clock;
using kernarium::relay::Frame;
using kernarium::relay::kDeadline;
using kernarium::relay::kMaxFrame;
using kernarium::relay::Profile;
using namespace std::chrono_literals;

constexpr uint32_t kSystemUid = 1000;

bool parse(std::string_view value, unsigned& result) {
    const auto end = value.data() + value.size();
    const auto parsed = std::from_chars(value.data(), end, result);
    return parsed.ec == std::errc{} && parsed.ptr == end;
}

// Section 3.6. The init entry specifies the length-prefixed frame profile.
bool valid(const Profile& profile) {
    return profile.port > 0 && profile.port <= 65535 && profile.version <= 255
            && profile.header >= 5 + profile.magic.size()
            && profile.maximum >= profile.header && profile.maximum <= kMaxFrame;
}

unique_fd acceptMonitor(int listener) {
    unique_fd socket(accept4(listener, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK));
    if (socket.get() < 0) {
        return {};
    }
    ucred credential{};
    socklen_t length = sizeof(credential);
    if (getsockopt(socket.get(), SOL_SOCKET, SO_PEERCRED, &credential, &length) != 0
            || length != sizeof(credential) || credential.uid != kSystemUid) {
        return {};
    }
    char* context = nullptr;
    if (getpeercon(socket.get(), &context) != 0) {
        return {};
    }
    const bool isSystemServer = std::string_view(context) == "u:r:system_server:s0";
    freecon(context);
    return isSystemServer ? std::move(socket) : unique_fd{};
}

unique_fd acceptHost(int listener) {
    sockaddr_vm peer{};
    socklen_t length = sizeof(peer);
    unique_fd socket(accept4(listener, reinterpret_cast<sockaddr*>(&peer), &length,
                             SOCK_CLOEXEC | SOCK_NONBLOCK));
    if (length != sizeof(peer) || peer.svm_family != AF_VSOCK || peer.svm_cid != VMADDR_CID_HOST) {
        return {};
    }
    return socket;
}

short events(const Frame& incoming, const Frame& outgoing) {
    return static_cast<short>((incoming.ready() ? POLLOUT : 0) | (outgoing.ready() ? 0 : POLLIN));
}

bool failed(short events) {
    return (events & (POLLERR | POLLHUP | POLLNVAL | POLLRDHUP)) != 0;
}

int pollTimeout(Clock::time_point deadline) {
    if (deadline == Clock::time_point::max()) {
        return -1;
    }
    return static_cast<int>(std::max(0ms, std::chrono::ceil<std::chrono::milliseconds>(
                                                deadline - Clock::now())).count());
}

void run(const Profile& profile, int unixListener, int hostListener) {
    unique_fd monitor;
    unique_fd host;
    Frame toMonitor(profile);
    Frame toHost(profile);
    auto replacementDeadline = Clock::time_point::max();
    const auto reset = [&] {
        monitor.reset();
        host.reset();
        toMonitor.clear();
        toHost.clear();
        replacementDeadline = Clock::time_point::max();
    };

    // Section 3.6. A relay process owns exactly one pair and no queued frames.
    for (;;) {
        const bool paired = monitor.get() >= 0 && host.get() >= 0;
        std::array<pollfd, 4> polls{{
            {unixListener, POLLIN, 0},
            {hostListener, POLLIN, 0},
            {monitor.get(), static_cast<short>(POLLRDHUP | (paired ? events(toMonitor, toHost) : 0)), 0},
            {host.get(), static_cast<short>(POLLRDHUP | (paired ? events(toHost, toMonitor) : 0)), 0},
        }};
        const auto deadline = std::min({replacementDeadline, toMonitor.deadline(), toHost.deadline()});
        if (poll(polls.data(), polls.size(), pollTimeout(deadline)) < 0) {
            if (errno == EINTR) {
                continue;
            }
            return;
        }
        if (failed(polls[0].revents) || failed(polls[1].revents)) {
            return;
        }
        if (Clock::now() >= deadline || failed(polls[2].revents) || failed(polls[3].revents)) {
            reset();
            continue;
        }
        if (polls[0].revents & POLLIN) {
            auto next = acceptMonitor(unixListener);
            if (next.get() >= 0 && monitor.get() < 0) {
                monitor = std::move(next);
                replacementDeadline = Clock::time_point::max();
                continue;
            }
        }
        if (polls[1].revents & POLLIN) {
            auto next = acceptHost(hostListener);
            if (next.get() >= 0 && monitor.get() >= 0) {
                if (host.get() >= 0) {
                    // The replacement must start with a fresh HELLO_G and epoch.
                    reset();
                    replacementDeadline = Clock::now() + kDeadline;
                }
                host = std::move(next);
                continue;
            }
        }
        if (paired && (((polls[2].revents & POLLIN) && !toHost.read(monitor.get()))
                || ((polls[3].revents & POLLIN) && !toMonitor.read(host.get()))
                || ((polls[2].revents & POLLOUT) && !toMonitor.write(monitor.get()))
                || ((polls[3].revents & POLLOUT) && !toHost.write(host.get())))) {
            reset();
        }
    }
}

}  // namespace

int main(int argc, char** argv) {
    Profile profile{};
    if (argc != 7 || !parse(argv[1], profile.port) || !parse(argv[4], profile.version)
            || !parse(argv[5], profile.header) || !parse(argv[6], profile.maximum)) {
        return 1;
    }
    profile.magic = std::string_view(argv[3]) == "-" ? std::string_view{} : argv[3];
    if (!valid(profile)) {
        return 1;
    }
    unique_fd unixListener(android_get_control_socket(argv[2]));
    unique_fd hostListener(socket(AF_VSOCK, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0));
    sockaddr_vm address{};
    address.svm_family = AF_VSOCK;
    address.svm_cid = VMADDR_CID_ANY;
    address.svm_port = profile.port;
    if (unixListener.get() < 0 || hostListener.get() < 0
            || fcntl(unixListener.get(), F_SETFL, O_NONBLOCK) != 0
            || listen(unixListener.get(), 1) != 0
            || bind(hostListener.get(), reinterpret_cast<const sockaddr*>(&address), sizeof(address)) != 0
            || listen(hostListener.get(), 1) != 0) {
        std::fprintf(stderr, "clipboard relay listener setup failed: %d\n", errno);
        return 1;
    }
    run(profile, unixListener.get(), hostListener.get());
    return 1;
}
