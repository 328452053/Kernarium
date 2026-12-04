// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import Testing
@testable import Andarium

/// The runtime's four port forwarding calls, played with the rules of the real
/// runtime (runtime API 60), so the application's half is driven as it will be:
/// the forwards are held by number, a change is checked against what is held
/// (`ESTALE`, `ENOSPC`, `EEXIST`, `EADDRINUSE`, `EINVAL`), an offline change is
/// recorded and settled with no bind, an online one binds first and a refused
/// bind leaves the list as it was, except for a forward turned on, which is
/// committed with its reason; a narrowing is committed before its loopback
/// bind. The worker binds every pending forward at its next pass (`workerPass`)
/// with no check; a check waits for that pass and retries every failed bind
/// that may be tried again. A number is never zero.
private nonisolated final class FakeForwardRuntime: @unchecked Sendable {
    private let lock = NSLock()
    private var entries: [PortForwardRuntimeStatus] = []
    private var loaded = true
    private var online = false
    private var masterOn = true
    private var waiting = false
    private var held: [UInt16: UInt8] = [:]
    private var denied: Set<UInt16> = []
    private var forced: Int32?
    private var rules: [(matches: Change, answer: Int32)] = []
    private var log: [String] = []
    private var changeThreadsOnMain: [Bool] = []
    private var changeCount = 0
    /// The next change, once the runtime has committed it, waits here for its answer to be let go.
    private var changeGate: DispatchSemaphore?
    private var changeWaiting = false
    /// The next check waits here, and the one after it answers `forcedCheck`.
    private var checkGate: DispatchSemaphore?
    private var forcedCheck: Int32?

    // MARK: What a test sets and reads

    func setLoaded(_ value: Bool) { lock.withLock { loaded = value } }
    func hold(_ port: UInt16, protocols: UInt8 = PortForwardRuntimeRecord.tcp) {
        lock.withLock { held[port] = protocols }
    }
    /// Another app lets the port go.
    func release(_ port: UInt16) { lock.withLock { held[port] = nil } }
    func deny(_ port: UInt16) { lock.withLock { _ = denied.insert(port) } }
    func setWaitingForResume(_ value: Bool) { lock.withLock { waiting = value } }
    /// The answer of the next change, in place of its own.
    func force(_ result: Int32) { lock.withLock { forced = result } }
    typealias Change = @Sendable (PortForwardRuntimeRecord?, PortForwardRuntimeRecord?) -> Bool
    /// The next change that `matches` is answered `result`, once, in place of
    /// its own. A forced answer commits nothing: it is what the runtime says
    /// when the run ended or its bound passed under the call.
    func answer(_ result: Int32, whenChange matches: @escaping Change) {
        lock.withLock { rules.append((matches, result)) }
    }
    /// A forward turned on: the record that is off, then on.
    static let aTurnOn: Change = { before, after in before?.enabled == false && after?.enabled == true }
    /// An off record removed.
    static let anOffRecordRemoved: Change = { before, after in before?.enabled == false && after == nil }
    /// The answer of the next check, in place of its own (no pass is made).
    func forceCheck(_ result: Int32) { lock.withLock { forcedCheck = result } }

    /// The next change is committed and its answer is held until the returned
    /// call lets it go: the time between the runtime's commit and the
    /// application's save.
    func holdNextChange() -> () -> Void {
        let gate = DispatchSemaphore(value: 0)
        lock.withLock { changeGate = gate }
        return { gate.signal() }
    }
    var aChangeIsHeld: Bool { lock.withLock { changeWaiting } }

    /// The next check waits until the returned call lets it go.
    func holdNextCheck() -> () -> Void {
        let gate = DispatchSemaphore(value: 0)
        lock.withLock { checkGate = gate }
        return { gate.signal() }
    }

    /// The worker's next pass: every pending bind is made, with no check.
    func workerPass() {
        lock.withLock {
            for index in entries.indices where entries[index].isSettling { entries[index] = bound(entries[index]) }
        }
    }

    /// The network opens: the saved forwards that are on are bound.
    func setOnline(_ value: Bool) {
        lock.withLock {
            online = value
            for index in entries.indices { entries[index] = settled(entries[index]) }
        }
    }

    /// Something an earlier run of the process left in the runtime.
    func seed(_ record: PortForwardRuntimeRecord) {
        lock.withLock { entries.append(PortForwardRuntimeStatus(record: record)) }
    }

    /// The runtime loses the forward on this port (a record that was never held, or that a stop took).
    func drop(_ port: UInt16) { lock.withLock { entries.removeAll { $0.record.hostPort == port } } }

    var saved: [PortForwardRuntimeRecord] { lock.withLock { entries.map(\.record) } }
    var events: [String] { lock.withLock { log } }
    var changes: Int { lock.withLock { changeCount } }
    var checks: Int { lock.withLock { log.filter { $0 == "check" }.count } }
    var enables: [Bool] {
        lock.withLock { log.compactMap { $0 == "enable on" ? true : $0 == "enable off" ? false : nil } }
    }
    /// The last change was not made on the main thread: the hand-over's changes are made there (they wait for nothing), a request's are not.
    var lastChangeRanOffTheMainThread: Bool { lock.withLock { changeThreadsOnMain.last == false } }
    func note(_ event: String) { lock.withLock { log.append(event) } }
    /// What the runtime says of the forward with this number.
    func status(ofHostPort port: UInt16) -> PortForwardRuntimeStatus? {
        lock.withLock { entries.first { $0.record.hostPort == port } }
    }

    // MARK: The calls

    var calls: PortForwardingCalls {
        PortForwardingCalls(
            change: { [self] before, after in change(before, after) },
            enable: { [self] on in enable(on) },
            states: { [self] in states() },
            check: { [self] in check() })
    }

    private func bound(_ status: PortForwardRuntimeStatus) -> PortForwardRuntimeStatus {
        var status = status
        status.error = 0
        status.failedProtocol = 0
        status.listening = false
        guard status.record.enabled else { return status }
        for protocolBit in [PortForwardRuntimeRecord.tcp, PortForwardRuntimeRecord.udp]
        where status.record.protocols & protocolBit != 0 {
            if denied.contains(status.record.hostPort) {
                status.error = EACCES
            } else if (held[status.record.hostPort] ?? 0) & protocolBit != 0 {
                status.error = EADDRINUSE
            }
            if status.error != 0 {
                status.failedProtocol = protocolBit
                return status
            }
        }
        status.listening = true
        return status
    }

    /// An entry as the network leaves it: bound when it is on and Android runs.
    private func settled(_ status: PortForwardRuntimeStatus) -> PortForwardRuntimeStatus {
        online && masterOn ? bound(status) : PortForwardRuntimeStatus(record: status.record)
    }

    private func validate(_ before: PortForwardRuntimeRecord?, _ after: PortForwardRuntimeRecord?) -> Int32 {
        if before == nil && after == nil { return -EINVAL }
        if before?.id == 0 || after?.id == 0 { return -EINVAL }
        if let before, let after, before.id != after.id { return -EINVAL }
        if let after, after.hostPort == 0 || after.guestPort == 0 || after.protocols == 0 || after.protocols > 3
            || (after.hostPort == 5555 && after.protocols & PortForwardRuntimeRecord.tcp != 0)
        {
            return -EINVAL
        }
        if let before, entries.first(where: { $0.record == before }) == nil { return -ESTALE }
        guard let after else { return 0 }
        if before == nil && entries.count >= PortForwardLimits.maximumForwards { return -ENOSPC }
        for other in entries.map(\.record) where other.id != before?.id {
            if other.id == after.id { return -EEXIST }
            if other.protocols & after.protocols == 0 { continue }
            if other.hostPort == after.hostPort
                || (other.protocols & after.protocols & PortForwardRuntimeRecord.udp != 0
                    && other.guestPort == after.guestPort)
            {
                return -EADDRINUSE
            }
        }
        return 0
    }

    private func change(_ before: PortForwardRuntimeRecord?, _ after: PortForwardRuntimeRecord?) -> (
        result: Int32, detail: PortForwardRuntimeStatus?
    ) {
        let answer = commit(before, after)
        let gate = lock.withLock { () -> DispatchSemaphore? in
            defer { changeGate = nil }
            if changeGate != nil { changeWaiting = true }
            return changeGate
        }
        gate?.wait()
        lock.withLock { changeWaiting = false }
        return answer
    }

    private func commit(_ before: PortForwardRuntimeRecord?, _ after: PortForwardRuntimeRecord?) -> (
        result: Int32, detail: PortForwardRuntimeStatus?
    ) {
        lock.withLock {
            changeCount += 1
            changeThreadsOnMain.append(Thread.isMainThread)
            log.append("change")
            guard loaded else { return (-ENODEV, nil) }
            if let result = forced {
                forced = nil
                return (result, nil)
            }
            if let index = rules.firstIndex(where: { $0.matches(before, after) }) {
                return (rules.remove(at: index).answer, nil)
            }
            let invalid = validate(before, after)
            if invalid != 0 { return (invalid, after.map { PortForwardRuntimeStatus(record: $0, error: -invalid) }) }
            guard let after else {
                entries.removeAll { $0.record.id == before?.id }
                return (0, nil)
            }
            var next = PortForwardRuntimeStatus(record: after)
            if online && masterOn {
                let revoke = before.map { $0.enabled && !after.enabled || $0.external && !after.external } ?? false
                if revoke {
                    // Committed before the worker can run; a narrowing binds at the next pass.
                    if after.enabled { next.error = EAGAIN }
                } else {
                    let attempt = bound(next)
                    let turningOn = before.map { !$0.enabled && after.enabled } ?? false
                    if attempt.error != 0 && !turningOn { return (-attempt.error, attempt) }
                    next = attempt
                }
            }
            if let index = entries.firstIndex(where: { $0.record.id == after.id }) {
                entries[index] = next
            } else {
                entries.append(next)
            }
            return (0, next)
        }
    }

    private func enable(_ on: Bool) -> Int32 {
        lock.withLock {
            log.append(on ? "enable on" : "enable off")
            guard loaded else { return -ENODEV }
            masterOn = on
            for index in entries.indices { entries[index] = settled(entries[index]) }
            return 0
        }
    }

    private func states() -> [PortForwardRuntimeStatus]? {
        lock.withLock {
            guard loaded else { return nil }
            return entries.map { status in
                var status = status
                if waiting && online && masterOn && status.record.enabled {
                    status.error = EAGAIN
                    status.listening = false
                    status.waitingForResume = true
                }
                return status
            }
        }
    }

    private func check() -> Int32 {
        let (gate, answer) = lock.withLock { () -> (DispatchSemaphore?, Int32?) in
            log.append("check")
            defer { checkGate = nil }
            return (checkGate, forcedCheck)
        }
        gate?.wait()
        return lock.withLock {
            guard loaded else { return -ENODEV }
            if let answer {
                forcedCheck = nil
                return answer
            }
            // The pass, then every bind that failed and may be tried again.
            guard online && masterOn else { return 0 }
            for index in entries.indices
            where entries[index].record.enabled && !entries[index].listening && !entries[index].waitingForResume {
                entries[index] = bound(entries[index])
            }
            return 0
        }
    }
}

/// Port forwarding on the real runtime's seam, over the played runtime: what
/// the application hands over as a run starts, how it asks for each change and
/// reads the result, and what the model saves of it. The runtime's own rules
/// are the runtime's tests (`port_forward_gate_tests`, the provider's probes).
@Suite(.serialized)
@MainActor
struct LivePortForwardingTests {
    private let host = HostDevice(
        name: "iPhone", processorCount: 6, memory: MemoryPolicy(maximumsMiB: [4096]), freeStorageBytes: 40_000_000_000
    )
    private let system = SystemInfo(
        version: "17", release: "r2", kernel: "Linux 6.18", architecture: "arm64, 4 KiB pages", appVersion: "1")

    private let web = PortForward(name: "Web server", transport: .tcp, androidPort: 8080, otherDevices: true)
    private let ssh = PortForward(name: "SSH", transport: .tcp, androidPort: 22, devicePort: 2222)
    private let game = PortForward(name: "Game", transport: .udp, androidPort: 19132, on: false)

    private struct Rig {
        let runtime = FakeForwardRuntime()
        let effects = DispatchQueue(label: "test.effects")
        let forwarding: LivePortForwarding
        @MainActor init() {
            forwarding = LivePortForwarding(calls: runtime.calls, effects: effects)
        }
    }

    /// A normal run whose driver carries `rig`'s forwarding, with the forwards
    /// stored and handed over as a start does.
    private func running(
        _ rig: Rig, _ forwards: [PortForward]? = nil, allOn: Bool = true
    ) -> (AppModel, StubDriver) {
        let stored = forwards ?? [web, ssh, game]
        var guest = Guest.fresh(on: host)
        guest.portForwards = stored
        guest.portForwardingOn = allOn
        let model = AppModel(guest: guest, host: host, system: system, capabilities: .device, createRequirementBytes: 1)
        let driver = StubDriver(plan: .normal)
        driver.portForwarding = rig.forwarding
        model.driver = driver
        model.phase = .running(.normal)
        model.handPortForwardsToRuntime()
        return (model, driver)
    }

    private func draft(_ forward: PortForward, _ edit: (inout PortForwardDraft) -> Void) -> PortForwardDraft {
        var draft = PortForwardDraft(forward)
        edit(&draft)
        return draft
    }

    private func port(_ record: PortForwardRuntimeRecord) -> Int { Int(record.hostPort) }

    // MARK: The hand-over

    @Test func theHandOverWaitsForTheRuntimeToBeLoadedAndGoesInOnce() {
        let rig = Rig()
        rig.runtime.setLoaded(false)
        rig.forwarding.setPortForwards([web, ssh, game], on: false)
        #expect(rig.runtime.saved.isEmpty)
        #expect(rig.forwarding.portForwardStates().isEmpty, "nothing to read before the runtime answers")

        rig.runtime.setLoaded(true)
        rig.forwarding.runtimeLoaded()
        #expect(rig.runtime.saved.map(port) == [8080, 2222, 19132])
        #expect(rig.runtime.saved.map(\.enabled) == [true, true, false], "each forward's own switch")
        #expect(rig.runtime.saved.map(\.external) == [true, false, false])
        #expect(rig.runtime.saved.map(\.protocols) == [1, 1, 2])
        #expect(rig.runtime.enables == [false], "the switch for all follows the list")

        let calls = rig.runtime.changes
        rig.forwarding.runtimeLoaded()
        #expect(rig.runtime.changes == calls && rig.runtime.enables == [false], "handed over once")
    }

    @Test func theHandOverReplacesWhatAnEarlierRunLeftInTheRuntime() {
        let rig = Rig()
        rig.runtime.seed(
            PortForwardRuntimeRecord(id: 99, hostPort: 9999, guestPort: 1, protocols: 1, enabled: true, external: true))
        rig.runtime.seed(
            PortForwardRuntimeRecord(id: 98, hostPort: 8080, guestPort: 1, protocols: 1, enabled: true, external: false))
        rig.forwarding.setPortForwards([web], on: true)
        #expect(rig.runtime.saved.map(port) == [8080])
        #expect(rig.runtime.saved.first?.id != 98)
        #expect(rig.forwarding.portForwardStates().keys.sorted { $0.uuidString < $1.uuidString } == [web.id])
    }

    @Test func aForwardTheRuntimeDoesNotAcceptAtTheStartIsLeftOutAndMendedByItsFirstChange() async {
        let rig = Rig()
        // A damaged record: a second forward on the same port and protocol.
        let clash = PortForward(name: "Clash", transport: .tcp, androidPort: 81, devicePort: 8080)
        let (model, _) = running(rig, [web, clash])
        #expect(rig.runtime.saved.map(port) == [8080])
        #expect(model.session.portForwarding.states[clash.id] == nil)

        // Deleting it has nothing to close.
        let before = rig.runtime.changes
        #expect(await model.deletePortForward(clash.id))
        #expect(rig.runtime.changes == before)
        #expect(model.portForwards == [web])

        // Another start with the same record: moving its port mends it, and the change adds it.
        let other = Rig()
        let (again, _) = running(other, [web, clash])
        #expect(other.runtime.saved.map(port) == [8080])
        let moved = draft(clash) { $0.devicePortText = "8081" }
        #expect(await again.applyPortForward(moved, to: clash) == .applied)
        #expect(other.runtime.saved.map(port) == [8080, 8081])
        #expect(again.portForward(clash.id)?.devicePort == 8081)
    }

    // MARK: Reading

    @Test func theStatesAreReadByForwardAndCarryEveryReason() {
        let rig = Rig()
        let busy = PortForward(name: "Busy", transport: .tcpAndUdp, androidPort: 90, devicePort: 9090)
        let blocked = PortForward(name: "Blocked", transport: .udp, androidPort: 91, devicePort: 9191)
        let (model, _) = running(rig, [web, ssh, game, busy, blocked])
        // Offline: nothing is served.
        #expect(model.session.portForwarding.states.values.allSatisfy { $0 == .notServed })

        rig.runtime.hold(9090, protocols: PortForwardRuntimeRecord.udp)
        rig.runtime.deny(9191)
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        let states = model.session.portForwarding.states
        #expect(states[web.id] == .listening)
        #expect(states[ssh.id] == .listening)
        #expect(states[game.id] == .notServed, "its own switch is off")
        #expect(states[busy.id] == .failed(.inUse(.udp)), "the half that failed is named")
        #expect(states[blocked.id] == .failed(.notAllowed(.udp)))

        rig.runtime.setWaitingForResume(true)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .failed(.waitingForResume))
        #expect(model.session.portForwarding.states[game.id] == .notServed)
    }

    // MARK: Requests

    @Test func anAddIsSentWithItsNumberAndTheRecordHoldsWhatTheRuntimeApplied() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        let added = PortForward(name: "SSH", transport: .tcp, androidPort: 22, devicePort: 2222)
        #expect(await model.addPortForward(PortForwardDraft(added)) != nil)
        #expect(rig.runtime.saved.map(port) == [8080, 2222])
        #expect(rig.runtime.lastChangeRanOffTheMainThread, "a request waits for the runtime off the main actor")
        #expect(model.portForwards.count == 2)
        #expect(model.session.portForwarding.states.values.allSatisfy { $0 == .listening })
    }

    @Test func anAddForAPortAnotherAppHoldsIsRefusedAndCreatesNothing() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        rig.runtime.hold(2222)
        let result = await model.addPortForward(PortForwardDraft(ssh))
        #expect(
            result
                == .refused(
                    PortForwardProblem(place: .devicePort, text: PortForwardWords.reason(.inUse(.tcp), devicePort: 2222))))
        #expect(model.portForwards == [web], "nothing saved")
        #expect(rig.runtime.saved.map(port) == [8080], "nothing held")
        #expect(model.session.portForwarding.states.count == 1)
    }

    @Test func aChangeOfPortOntoAHeldOneIsRefusedAndTheOldForwardKeepsServing() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        rig.runtime.hold(2223)
        let moved = draft(ssh) { $0.devicePortText = "2223" }
        let result = await model.applyPortForward(moved, to: ssh)
        #expect(
            result
                == .refused(
                    PortForwardProblem(place: .devicePort, text: PortForwardWords.reason(.inUse(.tcp), devicePort: 2223))))
        #expect(model.portForward(ssh.id) == ssh)
        #expect(rig.runtime.saved.map(port) == [8080, 2222])
        #expect(model.session.portForwarding.states[ssh.id] == .listening)
    }

    @Test func aForwardTurnedOnWhoseBindIsRefusedIsAppliedAndReadsItsReason() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, game])
        rig.runtime.setOnline(true)
        rig.runtime.hold(19132, protocols: PortForwardRuntimeRecord.udp)
        await model.setPortForward(game.id, on: true)
        #expect(model.portForward(game.id)?.on == true, "committed, as the runtime holds it")
        #expect(model.session.portForwarding.states[game.id] == .failed(.inUse(.udp)))
        #expect(model.alert == nil, "the reason is on the forward, not in an alert")
    }

    @Test func aRefusedSwitchOrDeleteChangesNothingAndSaysWhy() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        rig.runtime.force(-EIO)
        await model.setPortForward(web.id, on: false)
        #expect(model.portForward(web.id)?.on == true)
        #expect(model.alert?.title == "Web server")
        model.alert = nil
        rig.runtime.force(-ETIMEDOUT)
        let deleted = await model.deletePortForward(ssh.id)
        #expect(!deleted)
        #expect(model.portForward(ssh.id) == ssh)
        #expect(rig.runtime.saved.map(port) == [8080, 2222])
    }

    @Test func aNarrowingIsFollowedByOneCheckSoItsStateIsTheBindsResult() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .listening)
        let checks = rig.runtime.checks
        #expect(await model.narrowPortForward(web.id) == .applied)
        #expect(rig.runtime.checks == checks + 1)
        #expect(model.portForward(web.id)?.otherDevices == false)
        #expect(rig.runtime.saved.first?.external == false)
        #expect(model.session.portForwarding.states[web.id] == .listening, "bound on its loopback address")
    }

    @Test func aNarrowingWhoseLoopbackBindIsRefusedIsStillSaved() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        rig.runtime.hold(8080)
        // Another app took the port the moment it was let go.
        #expect(await model.narrowPortForward(web.id) == .applied)
        #expect(model.portForward(web.id)?.otherDevices == false, "never wider than the person asked")
        #expect(model.session.portForwarding.states[web.id] == .failed(.inUse(.tcp)))
    }

    @Test func theSwitchForAllIsOneRequestThatTheRecordFollows() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        await model.setPortForwardingAll(on: false)
        #expect(rig.runtime.enables == [true, false])
        #expect(!model.portForwardingAllOn)
        #expect(model.session.portForwarding.states.values.allSatisfy { $0 == .notServed })
        await model.setPortForwardingAll(on: true)
        #expect(model.portForwardingAllOn)
        #expect(model.session.portForwarding.states.values.allSatisfy { $0 == .listening })
    }

    @Test func aRequestWithNoAnswerInItsBoundIsExpiredAndSavesNothing() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        rig.runtime.force(-ETIMEDOUT)
        let moved = draft(web) { $0.devicePortText = "8081" }
        let result = await model.applyPortForward(moved, to: web)
        #expect(
            result
                == .refused(
                    PortForwardProblem(place: .devicePort, text: PortForwardWords.reason(.other(.tcp), devicePort: 8081))))
        #expect(model.portForward(web.id) == web)
        #expect(rig.runtime.saved.map(port) == [8080])
        rig.runtime.force(-ECANCELED)
        #expect(await model.applyPortForward(moved, to: web) != .applied)
        #expect(model.portForward(web.id) == web)
    }

    // MARK: The return check

    @Test func theReturnCheckComesAfterAResumeStillInFlightOnTheEffectsQueue() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        let runtime = rig.runtime
        // A resume that has not finished when the application comes back.
        rig.effects.async {
            Thread.sleep(forTimeInterval: 0.2)
            runtime.note("resume")
        }
        model.portForwardingBecameActive()
        let deadline = ContinuousClock.now + .seconds(10)
        while rig.runtime.checks == 0, ContinuousClock.now < deadline { try? await Task.sleep(for: .milliseconds(10)) }
        #expect(rig.runtime.events.filter { $0 != "change" && !$0.hasPrefix("enable") } == ["resume", "check"])
    }

    // MARK: A change in flight across a restart or a power off

    private func eventually(_ condition: () -> Bool) async -> Bool {
        let deadline = ContinuousClock.now + .seconds(10)
        while !condition(), ContinuousClock.now < deadline { try? await Task.sleep(for: .milliseconds(10)) }
        return condition()
    }

    private func newForward(androidPort: Int, devicePort: Int, otherDevices: Bool) -> PortForwardDraft {
        var draft = PortForwardDraft()
        draft.name = "Echo"
        draft.androidPortText = String(androidPort)
        draft.devicePortText = String(devicePort)
        draft.otherDevices = otherDevices
        return draft
    }

    @Test func anAddAnsweredAfterAnInPlaceRestartIsSavedAndNothingElseGoesOutMeanwhile() async throws {
        let rig = Rig()
        let (model, driver) = running(rig, [web])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let adding = Task { await model.addPortForward(newForward(androidPort: 7, devicePort: 7007, otherDevices: true)) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })

        // Android's Restart replaces the session; the runtime's request is still out.
        model.restart()
        #expect(model.session.portForwarding.busy, "the restart does not end the request")
        let changes = rig.runtime.changes
        await model.setPortForward(web.id, on: false)
        #expect(await model.deletePortForward(web.id) == false)
        #expect(rig.runtime.changes == changes, "nothing else is sent while the answer is out")

        letGo()
        #expect(await adding.value == .applied)
        let added = try #require(model.portForwards.first { $0.devicePort == 7007 })
        #expect(added.otherDevices, "saved as the runtime holds it, though the session was replaced")
        #expect(driver.savedGuest?.portForwards.contains { $0.devicePort == 7007 } == true, "written, not only held")
        #expect(!model.session.portForwarding.busy)
        #expect(rig.runtime.saved.map(port) == [8080, 7007])
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[added.id] == .listening, "the next boot's screen shows it")
        // The guard is released: the next change goes out.
        await model.setPortForward(web.id, on: false)
        #expect(model.portForward(web.id)?.on == false)
    }

    @Test func aWideningAnsweredAfterAnInPlaceRestartIsSaved() async {
        let rig = Rig()
        let (model, driver) = running(rig, [ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let wider = draft(ssh) { $0.otherDevices = true }
        let widening = Task { await model.applyPortForward(wider, to: ssh) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        model.restart()
        letGo()
        #expect(await widening.value == .applied)
        #expect(model.portForward(ssh.id)?.otherDevices == true)
        #expect(driver.savedGuest?.portForwards.first?.otherDevices == true)
        #expect(rig.runtime.saved.first?.external == true, "the runtime and the record agree")
    }

    @Test func aDeleteAnsweredAfterAPowerOffAndAStartIsSavedBeforeTheNextHandOver() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let deleting = Task { await model.deletePortForward(web.id) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        #expect(rig.runtime.saved.map(port) == [2222], "the runtime has committed the Delete")

        model.runEnded(RunEnd(result: 0), uptimeSeconds: 60)
        rig.runtime.setOnline(false)
        model.phase = .running(.normal)
        model.handPortForwardsToRuntime()
        #expect(rig.runtime.enables == [true], "the new hand-over waits for the answer that is out")
        #expect(rig.runtime.saved.map(port) == [2222])

        letGo()
        #expect(await deleting.value)
        #expect(model.portForwards == [ssh], "the Delete is saved")
        #expect(rig.runtime.enables == [true, true], "and then the saved list is handed over")
        #expect(rig.runtime.saved.map(port) == [2222])
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[ssh.id] == .listening)
        #expect(await model.deletePortForward(ssh.id), "a Delete after the hand-over reaches the number it made")
        #expect(rig.runtime.saved.isEmpty)
    }

    @Test func anAddAnsweredWhileTheGuestIsBeingErasedIsSavedBeforeTheFilesGoAndNeverAfter() async throws {
        let rig = Rig()
        let (model, driver) = running(rig, [web])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let adding = Task { await model.addPortForward(newForward(androidPort: 7, devicePort: 7007, otherDevices: true)) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        // A clean power off: the runtime's request is still out.
        model.runEnded(RunEnd(result: 0), uptimeSeconds: 60)
        rig.runtime.setOnline(false)

        // The erase takes its time after the files are gone.
        driver.eraseHeld = true
        model.erase()
        #expect(model.busy != nil)
        // Without the wait for the answer the erase has deleted the files by now.
        try await Task.sleep(for: .milliseconds(100))
        letGo()
        #expect(await adding.value == .applied)
        driver.eraseHeld = false
        #expect(await eventually { model.busy == nil })
        #expect(driver.erased == 1)
        #expect(model.guest == nil)
        #expect(driver.savedGuest == nil, "a fresh load from the files finds no guest: the answer did not write it back")
    }

    @Test func aDeleteAnsweredAcrossAPowerOffIsSavedBeforeASnapshotRestoreTakesTheGuest() async throws {
        let rig = Rig()
        let (model, driver) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let deleting = Task { await model.deletePortForward(web.id) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        model.runEnded(RunEnd(result: 0), uptimeSeconds: 60)
        rig.runtime.setOnline(false)

        let snapshots = FakeSnapshotDriver(items: [SnapshotSample.item("kept")])
        snapshots.holding = .restore
        model.snapshotDriver = snapshots
        let id = try #require(snapshots.items.first?.id)
        let restoring = Task { await model.restoreSnapshot(id) }
        // Without the wait for the answer the restore has taken the guest by now.
        try await Task.sleep(for: .milliseconds(100))
        letGo()
        #expect(await deleting.value)
        #expect(await eventually { snapshots.activity.operation == .restore })
        snapshots.release()
        #expect(await restoring.value.refusal == nil)

        #expect(model.portForwards == [ssh], "the deleted port is not in the guest the restore hands back")
        #expect(driver.savedGuest?.portForwards == [ssh], "nor on disk")
        model.phase = .running(.normal)
        model.handPortForwardsToRuntime()
        #expect(rig.runtime.saved.map(port) == [2222], "nor in the next run's hand-over")
    }

    @Test func aForwardWhoseDeferredHandOverMeetsAHeldPortIsKeptForACheckToBind() async throws {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let deleting = Task { await model.deletePortForward(ssh.id) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        model.runEnded(RunEnd(result: 0), uptimeSeconds: 60)
        rig.runtime.setOnline(false)
        model.phase = .running(.normal)
        model.handPortForwardsToRuntime()
        #expect(rig.runtime.enables == [true], "the new run's hand-over waits for the answer that is out")

        // The opposite order: the new run's network opens first, and another holder has the port.
        rig.runtime.hold(8080)
        rig.runtime.setOnline(true)
        letGo()
        #expect(await deleting.value)
        #expect(model.portForwards == [web])
        let kept = try #require(rig.runtime.status(ofHostPort: 8080), "the forward is in the runtime's list, not dropped")
        #expect(kept.record.enabled)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .failed(.inUse(.tcp)), "held, with its reason")

        rig.runtime.release(8080)
        model.portForwardingBecameActive()
        await model.portForwardingCheck?.value
        #expect(model.session.portForwarding.states[web.id] == .listening, "the check binds the saved forward")
    }

    /// The new run's hand-over, deferred behind a Delete of an earlier run, meets
    /// the network already up with another holder on `web`'s port: the Delete's
    /// answer lets it go in. `arrange` runs after the network is up and before
    /// the answer. Returns the model once the hand-over has run.
    private func aHandOverMeetingAHeldPort(_ rig: Rig, arrange: () -> Void) async -> AppModel {
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let deleting = Task { await model.deletePortForward(ssh.id) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        model.runEnded(RunEnd(result: 0), uptimeSeconds: 60)
        rig.runtime.setOnline(false)
        model.phase = .running(.normal)
        model.handPortForwardsToRuntime()
        rig.runtime.hold(8080)
        rig.runtime.setOnline(true)
        arrange()
        letGo()
        #expect(await deleting.value)
        return model
    }

    /// The network closes and opens again with the list the runtime kept, and the other holder lets the port go.
    private func theNetworkReopensWithThePortFree(_ rig: Rig) {
        rig.runtime.setOnline(false)
        rig.runtime.release(8080)
        rig.runtime.setOnline(true)
    }

    private func aCheck(_ model: AppModel) async {
        model.portForwardingBecameActive()
        await model.portForwardingCheck?.value
    }

    @Test func aTurnOnThatTheEndOfTheRunInterruptsIsNotARefusalAndTheNextCheckFinishesIt() async throws {
        let rig = Rig()
        let model = await aHandOverMeetingAHeldPort(rig) {
            // Only the fallback's turn-on is cancelled: the network stops under it.
            rig.runtime.answer(-ECANCELED, whenChange: FakeForwardRuntime.aTurnOn)
        }
        #expect(model.portForwards == [web])
        let kept = try #require(rig.runtime.status(ofHostPort: 8080), "the forward is not decided, and not dropped")
        #expect(!kept.record.enabled)

        theNetworkReopensWithThePortFree(rig)
        // The check that comes first is interrupted the same way: still not decided.
        rig.runtime.answer(-ECANCELED, whenChange: FakeForwardRuntime.aTurnOn)
        await aCheck(model)
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.count == 1, "never a second record")
        #expect(rig.runtime.status(ofHostPort: 8080)?.record.enabled == false)

        await aCheck(model)
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.count == 1, "exactly one record")
        #expect(rig.runtime.status(ofHostPort: 8080)?.record.enabled == true)
        #expect(model.session.portForwarding.states[web.id] == .listening, "bound, and the screen reads it")
        #expect(model.portForwards == [web], "Settings' saved rule is as it was")

        let changes = rig.runtime.changes
        await aCheck(model)
        #expect(rig.runtime.changes == changes, "nothing is left to settle")
    }

    @Test func anAddTheEndOfTheRunInterruptsBeforeTheRuntimeHoldsItIsAddedByTheNextCheck() async {
        let rig = Rig()
        // The first add itself is cancelled; whether the next check finds the runtime holding it or not, one record is bound.
        let model = await aHandOverMeetingAHeldPort(rig) {
            rig.runtime.answer(-ECANCELED, whenChange: { before, after in before == nil && after?.enabled == true })
        }
        theNetworkReopensWithThePortFree(rig)
        await aCheck(model)
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.count == 1)
        #expect(rig.runtime.status(ofHostPort: 8080)?.record.enabled == true)
        #expect(model.session.portForwarding.states[web.id] == .listening)
        #expect(model.portForwards == [web])
    }

    @Test func aRequestForAForwardWhoseAddIsNotDecidedIsMadeOnWhatTheRuntimeHolds() async {
        let rig = Rig()
        let model = await aHandOverMeetingAHeldPort(rig) {
            rig.runtime.answer(-ECANCELED, whenChange: FakeForwardRuntime.aTurnOn)
        }
        theNetworkReopensWithThePortFree(rig)
        // The switch is turned off before any check: the runtime holds the record off, the saved rule says on.
        await model.setPortForward(web.id, on: false)
        #expect(model.portForward(web.id)?.on == false, "applied, not refused for a record that was not the saved one")
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.map(\.enabled) == [false])
        #expect(await model.deletePortForward(web.id))
        #expect(rig.runtime.saved.isEmpty)
    }

    @Test func aTurnOnThatTheGateClosingUnderItsBindRefusesIsKeptOffForTheNextCheck() async throws {
        let rig = Rig()
        let model = await aHandOverMeetingAHeldPort(rig) {
            // The bind failed on the other holder, and the gate closed before the commit: the runtime answers the
            // bind's error, which no answer of a refusal can be told from, and commits nothing.
            rig.runtime.answer(-EADDRINUSE, whenChange: FakeForwardRuntime.aTurnOn)
        }
        #expect(model.portForwards == [web])
        let kept = try #require(rig.runtime.status(ofHostPort: 8080), "the saved rule is still held, off")
        #expect(!kept.record.enabled)

        theNetworkReopensWithThePortFree(rig)
        await aCheck(model)
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.count == 1, "exactly one record")
        #expect(rig.runtime.status(ofHostPort: 8080)?.listening == true)
        #expect(model.session.portForwarding.states[web.id] == .listening)
        #expect(model.portForwards == [web], "Settings' saved rule is as it was")
    }

    @Test func aDeleteThatMeetsACheckWhoseTurnOnDidNotCommitLeavesNoRecordAfterTheNetworkReopens() async throws {
        let rig = Rig()
        let model = await aHandOverMeetingAHeldPort(rig) {
            rig.runtime.answer(-ECANCELED, whenChange: FakeForwardRuntime.aTurnOn)
        }
        // The check's turn-on answers the bind's error and commits nothing; its answer is held, and the Delete comes.
        rig.runtime.answer(-EADDRINUSE, whenChange: FakeForwardRuntime.aTurnOn)
        let letGo = rig.runtime.holdNextChange()
        model.portForwardingBecameActive()
        #expect(await eventually { rig.runtime.aChangeIsHeld })
        let deleting = Task { await model.deletePortForward(web.id) }
        try await Task.sleep(for: .milliseconds(100))
        letGo()
        #expect(await deleting.value)
        await model.portForwardingCheck?.value
        #expect(model.portForwards.isEmpty)

        theNetworkReopensWithThePortFree(rig)
        await aCheck(model)
        #expect(rig.runtime.saved.isEmpty, "nothing is left that serves a forward nobody saved")
    }

    @Test func aCheckThatStartsWhileADeleteIsOutDoesNotAddTheDeletedForwardBack() async throws {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let deleting = Task { await model.deletePortForward(web.id) }
        #expect(await eventually { rig.runtime.aChangeIsHeld }, "the runtime has committed the Delete")
        model.portForwardingBecameActive()
        try await Task.sleep(for: .milliseconds(100))
        letGo()
        #expect(await deleting.value)
        await model.portForwardingCheck?.value
        #expect(rig.runtime.saved.map(port) == [2222], "the check read the list after the Delete was saved, not before")
    }

    @Test func aRuntimeForwardThatNoSavedRuleOwnsIsRemovedByOneCheck() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        rig.runtime.seed(
            PortForwardRuntimeRecord(id: 99, hostPort: 9090, guestPort: 9, protocols: 1, enabled: true, external: true))
        rig.runtime.setOnline(true)
        #expect(rig.runtime.status(ofHostPort: 9090)?.listening == true, "it serves, though no rule says so")
        await aCheck(model)
        #expect(rig.runtime.saved.map(port) == [8080, 2222])
    }

    @Test func anEnabledSavedRuleTheRuntimeDoesNotHoldListensAfterOneCheck() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        rig.runtime.drop(8080)
        #expect(rig.runtime.status(ofHostPort: 8080) == nil)
        await aCheck(model)
        #expect(rig.runtime.saved.filter { $0.hostPort == 8080 }.count == 1)
        #expect(model.session.portForwarding.states[web.id] == .listening)
        #expect(rig.runtime.status(ofHostPort: 2222)?.listening == true, "the other forward is not touched")
    }

    @Test func aRuleTheUserSwitchedOffStaysOffThroughChecks() async {
        let rig = Rig()
        let (model, _) = running(rig, [web, ssh])
        rig.runtime.setOnline(true)
        await model.setPortForward(web.id, on: false)
        #expect(model.portForward(web.id)?.on == false)
        await aCheck(model)
        #expect(rig.runtime.status(ofHostPort: 8080)?.record.enabled == false)
        #expect(rig.runtime.status(ofHostPort: 8080)?.listening == false)

        // The runtime loses the record: the rule comes back off, not on.
        rig.runtime.drop(8080)
        await aCheck(model)
        #expect(rig.runtime.status(ofHostPort: 8080)?.record.enabled == false)
        #expect(rig.runtime.status(ofHostPort: 8080)?.listening == false)
        #expect(model.session.portForwarding.states[web.id] != .listening)
        #expect(rig.runtime.status(ofHostPort: 2222)?.listening == true)
    }

    @Test func aHandOverWithTheNetworkUpStillRefusesWhatTheListRefuses() {
        let rig = Rig()
        rig.runtime.setOnline(true)
        let twin = PortForward(name: "Twin", transport: .tcp, androidPort: 81, devicePort: 8080)
        rig.forwarding.setPortForwards([web, twin, ssh], on: true)
        #expect(rig.runtime.saved.map(port) == [8080, 2222], "a second forward on the port is refused as the list refuses it")
        #expect(rig.forwarding.portForwardStates().keys.contains(twin.id) == false)
    }

    @Test func aHandOverWaitsForARequestThatIsOutSoAnAnswerNeverTouchesTheNewBook() async {
        let rig = Rig()
        let forwarding = rig.forwarding
        forwarding.setPortForwards([web, ssh], on: true)
        rig.runtime.setOnline(true)
        let letGo = rig.runtime.holdNextChange()
        let gone = PortForwardRequest(change: .forward(before: web, after: nil))
        let deleting = Task { await forwarding.requestPortForward(gone) }
        #expect(await eventually { rig.runtime.aChangeIsHeld })

        // The next run's hand-over, from a list that does not know the Delete yet.
        forwarding.setPortForwards([web, ssh], on: true)
        #expect(rig.runtime.saved.map(port) == [2222], "nothing is installed over the answer that is out")

        letGo()
        #expect(await deleting.value == .applied)
        #expect(rig.runtime.saved.map(port) == [8080, 2222], "installed once the answer is in, with numbers of its own")
        #expect(await forwarding.requestPortForward(gone) == .applied)
        #expect(rig.runtime.saved.map(port) == [2222], "the second Delete removes the record the hand-over made")
        #expect(forwarding.portForwardStates().keys.contains(web.id) == false)
    }

    @Test func aSecondHandOverOnTheSameAdapterContinuesTheNumbersAndRequestsStillWork() async {
        let rig = Rig()
        rig.forwarding.setPortForwards([web], on: true)
        let first = rig.runtime.saved.map(\.id).max() ?? 0
        rig.forwarding.setPortForwards([web, ssh], on: true)
        #expect(rig.runtime.saved.map(port) == [8080, 2222])
        #expect(rig.runtime.saved.allSatisfy { $0.id > first }, "a number is never used twice")
        let gone = PortForwardRequest(change: .forward(before: ssh, after: nil))
        #expect(await rig.forwarding.requestPortForward(gone) == .applied)
        #expect(rig.runtime.saved.map(port) == [8080])
    }

    @Test func aHandOverWhoseDeleteFailsLeavesTheOldForwardAndAddsWhatItCan() {
        let rig = Rig()
        rig.runtime.seed(
            PortForwardRuntimeRecord(id: 99, hostPort: 8080, guestPort: 1, protocols: 1, enabled: true, external: true))
        rig.runtime.force(-EIO)
        rig.forwarding.setPortForwards([web, ssh], on: true)
        #expect(rig.runtime.saved.map(port) == [8080, 2222], "the record that would not go stays; the port it holds refuses the first")
        #expect(rig.runtime.saved.first?.id == 99)
        #expect(rig.forwarding.portForwardStates().keys.contains(web.id) == false, "no screen row for what the book does not name")
        #expect(rig.forwarding.portForwardStates().keys.contains(ssh.id))
    }

    @Test func twoForwardsOfOneIdentityInstallTheFirstOnly() async {
        let rig = Rig()
        let twin = PortForward(id: web.id, name: "Twin", transport: .tcp, androidPort: 81, devicePort: 8081)
        rig.forwarding.setPortForwards([web, twin, ssh], on: true)
        #expect(rig.runtime.saved.map(port) == [8080, 2222], "the second of the identity is not installed")
        let gone = PortForwardRequest(change: .forward(before: web, after: nil))
        #expect(await rig.forwarding.requestPortForward(gone) == .applied)
        #expect(rig.runtime.saved.map(port) == [2222], "the Delete reaches the one that was installed")
    }

    // MARK: What a worker pass and a check do

    @Test func aNarrowingIsBoundByTheWorkersNextPassWithNoCheck() async {
        let rig = Rig()
        _ = running(rig, [web])
        rig.runtime.setOnline(true)
        let narrower = web.with(otherDevices: false)
        let request = PortForwardRequest(change: .forward(before: web, after: narrower))
        #expect(await rig.forwarding.requestPortForward(request) == .applied)
        #expect(rig.forwarding.portForwardStates()[web.id] == .notServed, "committed, its loopback bind not yet made")
        rig.runtime.workerPass()
        #expect(rig.forwarding.portForwardStates()[web.id] == .listening)
        #expect(rig.runtime.checks == 0, "the pass bound it: the check only waits for it")
    }

    @Test func aFailedBindIsTriedAgainByACheckOnceThePortIsFree() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.hold(8080)
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .failed(.inUse(.tcp)))
        rig.runtime.release(8080)
        rig.runtime.workerPass()
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .failed(.inUse(.tcp)), "a pass does not retry a failed bind")
        model.portForwardingBecameActive()
        await model.portForwardingCheck?.value
        #expect(model.session.portForwarding.states[web.id] == .listening, "a check does")
    }

    @Test func theRuntimeRefusesNumberZeroAndTheAdapterNeverSendsIt() {
        let rig = Rig()
        let zero = PortForwardRuntimeRecord(id: 0, hostPort: 8080, guestPort: 80, protocols: 1, enabled: true, external: false)
        #expect(rig.runtime.calls.change(nil, zero).result == -EINVAL)
        #expect(rig.runtime.calls.change(zero, nil).result == -EINVAL)
        rig.forwarding.setPortForwards([web, ssh, game], on: true)
        #expect(rig.runtime.saved.count == 3 && rig.runtime.saved.allSatisfy { $0.id != 0 })
    }

    // MARK: A check that does not complete

    @Test func aNarrowingIsSavedBeforeItsFollowUpCheckIsAnswered() async {
        let rig = Rig()
        let (model, driver) = running(rig, [web])
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        #expect(model.session.portForwarding.states[web.id] == .listening)
        let letGo = rig.runtime.holdNextCheck()
        let narrowing = Task { await model.narrowPortForward(web.id) }
        #expect(await eventually { rig.runtime.checks == 1 })

        // The check is out and the narrower record is already written: a relaunch now opens loopback only.
        #expect(model.portForward(web.id)?.otherDevices == false)
        #expect(driver.savedGuest?.portForwards.first?.otherDevices == false)
        let relaunch = Rig()
        _ = running(relaunch, driver.savedGuest?.portForwards ?? [])
        #expect(relaunch.runtime.saved.first?.external == false)

        letGo()
        #expect(await narrowing.value == .applied)
        #expect(model.session.portForwarding.states[web.id] == .listening)
    }

    @Test func aNarrowingStaysSavedWhenItsCheckDoesNotComplete() async {
        let rig = Rig()
        let (model, driver) = running(rig, [web])
        rig.runtime.setOnline(true)
        rig.runtime.forceCheck(-ETIMEDOUT)
        #expect(await model.narrowPortForward(web.id) == .applied)
        #expect(model.portForward(web.id)?.otherDevices == false)
        #expect(driver.savedGuest?.portForwards.first?.otherDevices == false)
        #expect(model.alert == nil, "the check's failure is in the log, not on the screen")
        #expect(model.session.portForwarding.states[web.id] == .notServed, "what the states say, until a check mends it")
        model.portForwardingPageAppeared()
        await model.portForwardingCheck?.value
        #expect(model.session.portForwarding.states[web.id] == .listening)
    }

    @Test func aReturnCheckThatDoesNotCompleteChangesNothingOnTheScreen() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        rig.runtime.setOnline(true)
        model.refreshPortForwarding()
        rig.runtime.forceCheck(-ETIMEDOUT)
        model.portForwardingBecameActive()
        await model.portForwardingCheck?.value
        #expect(rig.runtime.checks == 1)
        #expect(model.session.portForwarding.states[web.id] == .listening)
        #expect(model.alert == nil)
    }

    @Test func aHeldCheckDoesNotBlockLaterPauseWorkAndPageAppearancesDoNotStackChecks() async {
        let rig = Rig()
        let (model, _) = running(rig, [web])
        let runtime = rig.runtime
        runtime.setOnline(true)
        let letGo = runtime.holdNextCheck()
        model.portForwardingBecameActive()
        #expect(await eventually { runtime.checks == 1 })

        // A pause's marker queued behind the check on the effects queue: it must not wait for the runtime's worker.
        rig.effects.async { runtime.note("marker") }
        #expect(await eventually { runtime.events.contains("marker") }, "the pause queue is not behind the check")
        model.portForwardingPageAppeared()
        model.portForwardingPageAppeared()
        model.portForwardingPageAppeared()
        #expect(runtime.checks == 1, "page appearances do not stack checks")

        letGo()
        #expect(await eventually { model.portForwardingChecksOut == 0 })
        model.portForwardingPageAppeared()
        #expect(await eventually { runtime.checks == 2 })
        await model.portForwardingCheck?.value
    }

    // MARK: The real runtime, offline

    /// The loader's calls and the adapter over them on the runtime this process
    /// loads, with no network: what the runtime does with a record before a run
    /// (the structure's fields, the validation, the saved list). The list is
    /// the process's, so the test leaves it empty and the switch on.
    @Test func theLoadersCallsReachTheRealRuntimeAndSaveWhatTheyAreGiven() async throws {
        try #require(kernarium_runtime_loader_select(1) == 0, "the hosted process loads the Android runtime")
        let calls = PortForwardingCalls.loader
        for held in try #require(calls.states()) { _ = calls.change(held.record, nil) }
        defer {
            for held in calls.states() ?? [] { _ = calls.change(held.record, nil) }
            _ = calls.enable(true)
        }
        let record = PortForwardRuntimeRecord(
            id: 41, hostPort: 18080, guestPort: 80, protocols: 3, enabled: true, external: true)
        let added = calls.change(nil, record)
        #expect(added.result == 0)
        #expect(added.detail?.record == record && added.detail?.listening == false && added.detail?.error == 0)
        #expect(calls.states() == [PortForwardRuntimeStatus(record: record)])

        // The runtime's own rules, as the adapter reads them.
        var other = record
        other.id = 42
        #expect(calls.change(nil, other).result == -EADDRINUSE, "the same port and protocol")
        other.hostPort = 5555
        #expect(calls.change(nil, other).result == -EINVAL, "TCP 5555 is ADB over network's")
        other.protocols = 2
        other.hostPort = 18081
        #expect(calls.change(nil, other).result == -EADDRINUSE, "one UDP forward per port in Android")
        var zero = record
        zero.id = 0
        #expect(calls.change(nil, zero).result == -EINVAL, "a number is never zero")
        var stale = record
        stale.enabled = false
        #expect(calls.change(stale, record).result == -ESTALE, "the stored values must match")

        var off = record
        off.enabled = false
        #expect(calls.change(record, off).result == 0)
        #expect(calls.states()?.first?.record == off)
        #expect(calls.enable(false) == 0 && calls.enable(true) == 0)
        #expect(calls.check() == 0, "nothing to check without a network")

        // The adapter over the same calls: the app's forward by its own identity.
        let forwarding = LivePortForwarding(calls: calls, effects: DispatchQueue(label: "test.effects"))
        forwarding.setPortForwards([web, ssh], on: true)
        #expect(calls.states()?.map(\.record.hostPort) == [8080, 2222], "the earlier forward is gone")
        #expect(forwarding.portForwardStates() == [web.id: .notServed, ssh.id: .notServed])
        let moved = ssh.with(on: false)
        #expect(
            await forwarding.requestPortForward(PortForwardRequest(change: .forward(before: ssh, after: moved)))
                == .applied)
        #expect(calls.states()?.last?.record.enabled == false)
        let clash = PortForward(transport: .tcp, androidPort: 9, devicePort: 8080)
        #expect(
            await forwarding.requestPortForward(PortForwardRequest(change: .forward(before: nil, after: clash)))
                == .refused(.inUse(.tcp)))
        #expect(
            await forwarding.requestPortForward(PortForwardRequest(change: .forward(before: web, after: nil)))
                == .applied)
        #expect(calls.states()?.map(\.record.hostPort) == [2222])
    }

    // MARK: Where the entry is offered

    @Test func theRealRuntimeCarriesPortForwardingAndSettingsOffersTheEntry() throws {
        let model = AppModel(
            guest: Guest.fresh(on: host), host: host, system: system, capabilities: .device, createRequirementBytes: 1)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let systemDirectory = try #require(Bundle.main.resourceURL).appendingPathComponent(SystemFolder.name)
        let release = try SystemFolder.release(in: systemDirectory)
        let storage = TwoDiskStorage(
            locations: GuestLocations(directory: directory), release: release.identity, releaseDirectory: systemDirectory)
        let runtime = LiveRuntime(
            model: model, storage: storage, marker: PauseMarker(url: directory.appendingPathComponent("pause.json")))
        model.driver = runtime
        model.phase = .running(.normal)
        #expect(runtime.portForwarding is LivePortForwarding)
        #expect(model.offersPortForwarding)
        model.phase = .running(.recovery)
        #expect(!model.offersPortForwarding)
    }
}
