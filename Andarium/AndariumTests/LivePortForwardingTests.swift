// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AndariumCoreTestSupport
import Foundation
import Testing
@testable import Andarium

/// The runtime's four port forwarding calls, played with the rules of the real
/// runtime (runtime API 59), so the application's half is driven as it will be:
/// the forwards are held by number, a change is checked against what is held
/// (`ESTALE`, `ENOSPC`, `EEXIST`, `EADDRINUSE`, `EINVAL`), an offline change is
/// recorded and settled with no bind, an online one binds first and a refused
/// bind leaves the list as it was, except for a forward turned on, which is
/// committed with its reason; a narrowing is committed before its loopback
/// bind, which a check makes.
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
    private var log: [String] = []
    private var changeThreadsOnMain: [Bool] = []
    private var changeCount = 0

    // MARK: What a test sets and reads

    func setLoaded(_ value: Bool) { lock.withLock { loaded = value } }
    func hold(_ port: UInt16, protocols: UInt8 = PortForwardRuntimeRecord.tcp) {
        lock.withLock { held[port] = protocols }
    }
    func deny(_ port: UInt16) { lock.withLock { _ = denied.insert(port) } }
    func setWaitingForResume(_ value: Bool) { lock.withLock { waiting = value } }
    /// The answer of the next change, in place of its own.
    func force(_ result: Int32) { lock.withLock { forced = result } }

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
        lock.withLock {
            changeCount += 1
            changeThreadsOnMain.append(Thread.isMainThread)
            log.append("change")
            guard loaded else { return (-ENODEV, nil) }
            if let result = forced {
                forced = nil
                return (result, nil)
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
        lock.withLock {
            log.append("check")
            guard loaded else { return -ENODEV }
            for index in entries.indices where entries[index].isSettling { entries[index] = bound(entries[index]) }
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
