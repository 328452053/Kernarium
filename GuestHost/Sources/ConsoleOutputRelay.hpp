// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#import "KernariumRuntimeLoader.h"

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <mutex>
#include <utility>

namespace guesthost {

// The producer is a serial console thread. Registration and delivery share
// the main queue. Enqueue must submit asynchronously, never run inline.
class ConsoleOutputRelay final {
public:
    explicit ConsoleOutputRelay(void (^enqueue)(dispatch_block_t))
        : enqueue_([enqueue copy]) {}

    void replace(
        KernariumConsoleOutputHandler legacy,
        KernariumConsoleReadHandler read = nil,
        KernariumBoundedConsoleOutputHandler deliver = nil)
    {
        // Block captures (and a discarded buffer) are released outside the
        // lock. In particular a capture's dealloc may call back into the app.
        Handlers next {[legacy copy], [read copy], [deliver copy]};
        Handlers old;
        Pending discarded;
        {
            std::lock_guard lock(mutex_);
            old = std::exchange(handlers_, std::move(next));
            discarded = advanceEpoch();
        }
    }

    [[nodiscard]] bool hasHandler()
    {
        std::lock_guard lock(mutex_);
        return handlers_.legacy != nil || handlers_.bounded();
    }

    [[nodiscard]] bool bounded()
    {
        std::lock_guard lock(mutex_);
        return handlers_.bounded();
    }

    void markBoundary()
    {
        Pending discarded;
        {
            std::lock_guard lock(mutex_);
            if (handlers_.bounded())
                discarded = advanceEpoch();
        }
    }

    void forward(const void* bytes, std::size_t length)
    {
        if (bytes == nullptr || length == 0U)
            return;
        KernariumConsoleOutputHandler legacy;
        KernariumConsoleReadHandler read;
        uint64_t epoch;
        {
            std::lock_guard lock(mutex_);
            legacy = handlers_.legacy;
            read = handlers_.read;
            epoch = epoch_;
        }
        if (legacy != nil) {
            NSData* data = [NSData dataWithBytes:bytes length:length];
            enqueue_(^{ legacy(data); });
            return;
        }
        if (read != nil)
            read(bytes, length, epoch);
        bool schedule = false;
        {
            std::lock_guard lock(mutex_);
            if (epoch != epoch_ || handlers_.deliver == nil)
                return;
            pending_.append(bytes, length);
            schedule = !std::exchange(drainQueued_, true);
        }
        if (schedule)
            enqueue_(^{ drain(); });
    }

private:
    // A fixed allocation avoids capacity growth beyond the byte limit.
    // It is created by the producer only when there is data to retain.
    static constexpr std::size_t pendingLimit = 128 * 1024;
    struct Pending final {
        std::unique_ptr<void, decltype(&std::free)> bytes {nullptr, std::free};
        std::size_t size {};
        uint64_t dropped {};

        void append(const void* source, std::size_t length)
        {
            std::size_t keep = 0;
            if (dropped == 0U) {
                if (!bytes)
                    bytes.reset(std::malloc(pendingLimit));
                if (bytes) {
                    keep = std::min(length, pendingLimit - size);
                    std::memcpy(static_cast<char*>(bytes.get()) + size, source, keep);
                    size += keep;
                }
            }
            dropped += std::min<uint64_t>(length - keep,
                std::numeric_limits<uint64_t>::max() - dropped);
        }
    };

    struct Handlers final {
        KernariumConsoleOutputHandler legacy {nil};
        KernariumConsoleReadHandler read {nil};
        KernariumBoundedConsoleOutputHandler deliver {nil};

        [[nodiscard]] bool bounded() const { return read != nil || deliver != nil; }
    };

    // Called with mutex_ held. Leave the queue token alone: a block that has
    // not started can drain the new epoch, and must never retain the old one.
    Pending advanceEpoch()
    {
        ++epoch_;
        return std::exchange(pending_, {});
    }

    void drain()
    {
        Pending batch;
        KernariumBoundedConsoleOutputHandler deliver;
        uint64_t epoch;
        {
            std::lock_guard lock(mutex_);
            drainQueued_ = false;
            batch = std::exchange(pending_, {});
            deliver = handlers_.deliver;
            epoch = epoch_;
        }
        if (deliver != nil && (batch.size != 0U || batch.dropped != 0U)) {
            NSData* data = batch.size == 0U ? [NSData data] :
                [[NSData alloc] initWithBytesNoCopy:batch.bytes.release()
                                            length:batch.size freeWhenDone:YES];
            deliver(data, batch.dropped, epoch);
        }
    }

    void (^const enqueue_)(dispatch_block_t);
    std::mutex mutex_;
    Handlers handlers_;
    Pending pending_;
    uint64_t epoch_ {};
    bool drainQueued_ {};
};

} // namespace guesthost
