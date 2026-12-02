// SPDX-License-Identifier: GPL-2.0-or-later

#include "frame.hpp"

#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <cstdio>
#include <cstdlib>

namespace {

void require(bool condition, const char* message) {
    if (!condition) {
        std::fprintf(stderr, "FAIL clipboard relay: %s\n", message);
        std::exit(1);
    }
}

}  // namespace

int main() {
    using namespace kernarium::relay;
    const Profile profile{5562, "", 1, 44, kMaxFrame};
    int ends[2]{};
    require(socketpair(AF_UNIX, SOCK_STREAM, 0, ends) == 0, "create test stream");

    Frame frame(profile);
    require(frame.deadline() == Clock::time_point::max(), "an idle stream has no deadline");
    std::array<unsigned char, 48> header{44, 0, 0, 0, 1, 2};
    require(send(ends[0], header.data(), 1, 0) == 1, "send first byte");
    require(frame.read(ends[1]) && !frame.ready()
            && frame.deadline() != Clock::time_point::max(), "first byte begins a frame deadline");
    require(send(ends[0], header.data() + 1, 47, 0) == 47, "send remaining bytes");
    require(frame.read(ends[1]) && !frame.ready(), "body follows the bounded header");
    require(frame.read(ends[1]) && frame.ready(), "read full frame");
    require(frame.write(ends[1]) && !frame.ready(), "forward frame and release buffer");
    std::array<unsigned char, 48> forwarded{};
    require(recv(ends[0], forwarded.data(), forwarded.size(), MSG_WAITALL) == 48
            && forwarded == header, "forward bytes unchanged");

    header[0] = 39;
    require(send(ends[0], header.data(), 44, 0) == 44 && !frame.read(ends[1]), "reject short length");
    frame.clear();
    header[0] = 0xff;
    header[3] = 0x80;
    require(send(ends[0], header.data(), 44, 0) == 44 && !frame.read(ends[1]), "reject oversized length");
    frame.clear();
    header[0] = 40;
    header[3] = 0;
    header[4] = 2;
    require(send(ends[0], header.data(), 44, 0) == 44 && !frame.read(ends[1]), "reject wrong version");

    close(ends[1]);
    close(ends[0]);
    std::puts("PASS clipboard relay framing");
}
