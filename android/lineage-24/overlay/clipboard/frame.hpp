// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <sys/socket.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <string_view>
#include <vector>

namespace kernarium::relay {

using Clock = std::chrono::steady_clock;
inline constexpr auto kDeadline = std::chrono::seconds(2);
inline constexpr unsigned kMaxFrame = 44 + 4 + 393216;

struct Profile {
    unsigned port;
    std::string_view magic;
    unsigned version;
    unsigned header;
    unsigned maximum;
};

class Frame {
public:
    explicit Frame(const Profile& profile) : profile_(profile), bytes_(profile.maximum) {}

    bool ready() const { return received_ == size_; }
    Clock::time_point deadline() const { return deadline_; }

    void clear() {
        std::fill_n(static_cast<volatile unsigned char*>(bytes_.data()), received_, 0);
        received_ = 0;
        written_ = 0;
        size_ = profile_.header;
        deadline_ = Clock::time_point::max();
    }

    // Section 3.3 and 3.6. Read just the fixed header before trusting its length.
    bool read(int fd) {
        const ssize_t count = recv(fd, bytes_.data() + received_, size_ - received_, MSG_DONTWAIT);
        if (count <= 0) {
            return count < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK);
        }
        if (received_ == 0) {
            deadline_ = Clock::now() + kDeadline;
        }
        received_ += static_cast<size_t>(count);
        if (received_ == profile_.header) {
            uint32_t length = 0;
            for (unsigned index = 0; index < 4; ++index) {
                length |= static_cast<uint32_t>(bytes_[index]) << (8 * index);
            }
            if (length < profile_.header - 4 || length > profile_.maximum - 4
                    || !std::equal(profile_.magic.begin(), profile_.magic.end(), bytes_.begin() + 4)
                    || bytes_[4 + profile_.magic.size()] != profile_.version) {
                return false;
            }
            size_ = length + 4;
        }
        if (ready()) {
            deadline_ = Clock::now() + kDeadline;
        }
        return true;
    }

    // Section 3.6. A pending write prevents reading the next frame in this direction.
    bool write(int fd) {
        const ssize_t count = send(fd, bytes_.data() + written_, size_ - written_,
                                   MSG_DONTWAIT | MSG_NOSIGNAL);
        if (count <= 0) {
            return count < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK);
        }
        written_ += static_cast<size_t>(count);
        if (written_ == size_) {
            clear();
        }
        return true;
    }

private:
    const Profile& profile_;
    std::vector<unsigned char> bytes_;
    size_t received_ = 0;
    size_t written_ = 0;
    size_t size_ = profile_.header;
    Clock::time_point deadline_ = Clock::time_point::max();
};

}  // namespace kernarium::relay
