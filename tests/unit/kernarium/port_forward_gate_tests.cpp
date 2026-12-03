// SPDX-License-Identifier: GPL-2.0-or-later
#include "KernariumPortForwardGate.hpp"
#include "require.hpp"

#include <cerrno>
#include <cstdio>

int main()
{
    using uml::testing::require;
    kernarium::PortForwardGate gate;
    require(!gate.open(), "no boot holds the gate closed");
    gate.setBootEligible(true);
    require(gate.open(), "a selected normal boot opens the gate");
    gate.pause();
    require(!gate.open() && !gate.waitingForResume(), "quiesce closes the gate");
    gate.resume(-ETIMEDOUT);
    require(!gate.open() && gate.waitingForResume(), "an unanswered wake keeps the gate closed");
    gate.resume(0);
    require(gate.open() && !gate.waitingForResume(), "an accepted wake opens the gate");

    gate.pause();
    gate.setBootEligible(false);
    gate.resume(-EIO);
    require(!gate.open(), "a boot end closes the gate across a failed wake");
    gate.resume(0);
    require(!gate.open() && !gate.waitingForResume(), "a wake cannot make recovery eligible");
    gate.setBootEligible(true);
    require(gate.open(), "a normal boot after recovery opens the gate");
    gate.setBootEligible(false);
    gate.pause();
    gate.setBootEligible(true);
    require(!gate.open(), "selecting a boot during a pause cannot open a listener");
    gate.resume(0);
    require(gate.open(), "a resume with no suspended guest releases a held boot");
    std::puts("PASS: the forward gate follows boot eligibility, pause and confirmed wake");
}
