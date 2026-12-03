// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

namespace kernarium {

/* The runtime serializes these transitions with the corresponding provider
 * gate write. A close may be acknowledged after the runtime releases its
 * lock, so forwarding requests can still commit revocations during a pause. */
class PortForwardGate final {
public:
    void setBootEligible(bool eligible) noexcept { eligible_ = eligible; }
    void pause() noexcept { paused_ = true; }

    void resume(int result) noexcept
    {
        waitingForResume_ = result != 0 && paused_;
        if (result == 0)
            paused_ = false;
    }

    [[nodiscard]] bool open() const noexcept { return eligible_ && !paused_; }
    [[nodiscard]] bool waitingForResume() const noexcept { return waitingForResume_; }

private:
    bool eligible_ {};
    bool paused_ {};
    bool waitingForResume_ {};
};

} // namespace kernarium
