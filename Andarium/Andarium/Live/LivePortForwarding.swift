// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation

/// The runtime's four port forwarding calls (runtime API 60) as the loader
/// exports them, in the application's own types. A test supplies its own.
nonisolated struct PortForwardingCalls: Sendable {
    /// One saved record changes on a zero result: a nil `before` adds one and a
    /// nil `after` deletes it. `detail` is what the runtime says of the forward
    /// when it says anything. With a network it waits for the runtime's worker,
    /// up to its own bound, so a request never calls it on the main actor. The
    /// hand-over does: with no network it waits for nothing, and one deferred
    /// behind a request of an earlier run may run with the network up, where a
    /// bind the runtime refuses is kept with its reason for a check to try
    /// again, and a stalled worker holds it up to the runtime's bound.
    var change: @Sendable (PortForwardRuntimeRecord?, PortForwardRuntimeRecord?) -> (
        result: Int32, detail: PortForwardRuntimeStatus?
    )
    /// The switch for all. Zero when applied.
    var enable: @Sendable (Bool) -> Int32
    /// The saved forwards and what each does; nil when no runtime is loaded to answer.
    var states: @Sendable () -> [PortForwardRuntimeStatus]?
    /// The check of the runtime's listeners, UDP sockets and accepted connections.
    /// Zero when the worker made its pass; it waits for it, up to the runtime's bound.
    var check: @Sendable () -> Int32
}

nonisolated extension PortForwardingCalls {
    /// The loader's calls: the runtime that is loaded for the process.
    static let loader = PortForwardingCalls(
        change: { before, after in
            var detail = kernarium_runtime_port_forward_state()
            let result = withOptionalPointer(to: before.map(Self.c)) { old in
                withOptionalPointer(to: after.map(Self.c)) { new in
                    kernarium_runtime_loader_set_port_forwards(old, new, &detail)
                }
            }
            return (result, detail.forward.id == 0 ? nil : Self.status(detail))
        },
        enable: { kernarium_runtime_loader_enable_port_forwarding($0 ? 1 : 0) },
        states: {
            var buffer = [kernarium_runtime_port_forward_state](
                repeating: kernarium_runtime_port_forward_state(), count: PortForwardLimits.maximumForwards)
            let count = buffer.withUnsafeMutableBufferPointer {
                kernarium_runtime_loader_port_forward_states($0.baseAddress, $0.count)
            }
            guard count >= 0 else { return nil }
            return buffer.prefix(Int(count)).map(Self.status)
        },
        check: { kernarium_runtime_loader_check_port_forwards() })

    private static func c(_ record: PortForwardRuntimeRecord) -> kernarium_runtime_port_forward {
        kernarium_runtime_port_forward(
            id: record.id, host_port: record.hostPort, guest_port: record.guestPort, protocols: record.protocols,
            enabled: record.enabled ? 1 : 0, external: record.external ? 1 : 0)
    }

    private static func status(_ state: kernarium_runtime_port_forward_state) -> PortForwardRuntimeStatus {
        PortForwardRuntimeStatus(
            record: PortForwardRuntimeRecord(
                id: state.forward.id, hostPort: state.forward.host_port, guestPort: state.forward.guest_port,
                protocols: state.forward.protocols, enabled: state.forward.enabled != 0,
                external: state.forward.external != 0),
            error: state.error, failedProtocol: state.failed_protocol, listening: state.listening != 0,
            waitingForResume: state.waiting_for_resume != 0)
    }
}

nonisolated private func withOptionalPointer<Value, Result>(
    to value: Value?, _ body: (UnsafePointer<Value>?) -> Result
) -> Result {
    guard var value else { return body(nil) }
    return withUnsafePointer(to: &value) { body($0) }
}

/// Port forwarding's runtime half on the real runtime: the runtime's calls and
/// state reads, behind the seam the model uses. The runtime holds the forwards
/// for the run, installs them while Android runs and settles every change
/// within its own bound; this hands it the stored forwards and the switch for
/// all when a run starts, asks for every change, reads what each forward does
/// and sends the return check. The runtime's forwards are numbered; the
/// application's are found by their `UUID`, and the two are kept together here.
@MainActor
final class LivePortForwarding: PortForwardingSource {
    private let calls: PortForwardingCalls
    /// Where the requests wait for the runtime, in the order asked, apart from
    /// the pause's own calls: a request may wait for its bound.
    private let requests: DispatchQueue
    /// The queue of the runtime's other waiting calls: the return check comes
    /// after a resume that is still in flight.
    private let effects: DispatchQueue
    private var book = PortForwardRuntimeBook()
    /// The forwards and the switch the model handed over, until the runtime is
    /// loaded and holds them.
    private var handed: (forwards: [PortForward], on: Bool)?
    /// Requests whose answer from the runtime has not come back. A hand-over
    /// goes in only when none is out, so that an answer never lands in the
    /// book of a later hand-over.
    private var requestsOut = 0

    init(
        calls: PortForwardingCalls = .loader, effects: DispatchQueue,
        requests: DispatchQueue = DispatchQueue(label: "com.imxieyi.andarium.port-forwards", qos: .userInitiated)
    ) {
        self.calls = calls
        self.effects = effects
        self.requests = requests
    }

    // MARK: A run starts

    /// The model's hand-over as a run starts. The runtime may not be loaded yet;
    /// it is then handed over when it is (`runtimeLoaded`).
    func setPortForwards(_ forwards: [PortForward], on: Bool) {
        handed = (forwards, on)
        install()
    }

    /// The runtime is loaded and no run has started: what was handed over goes in.
    func runtimeLoaded() {
        install()
    }

    /// Makes the runtime's list the forwards that were handed over, whatever
    /// an earlier run of the process left in it, then the switch for all. The
    /// runtime has no network yet, so this binds nothing: the list is installed
    /// with the network. A hand-over that waited for a request may find the
    /// network up (`add`).
    private func install() {
        guard let handed, requestsOut == 0, let held = calls.states() else { return }
        var notRemoved = 0
        for status in held where calls.change(status.record, nil).result != 0 { notRemoved += 1 }
        book.releaseAll()
        var refused = 0
        for forward in handed.forwards.prefix(PortForwardLimits.maximumForwards) {
            // A forward is its identity: a second entry that carries one is not installed.
            guard book.id(of: forward.id) == nil else {
                refused += 1
                continue
            }
            let id = book.allocate()
            guard let record = PortForwardRuntimeRecord(forward, id: id), add(record) else {
                refused += 1
                continue
            }
            book.bind(forward.id, to: id)
        }
        _ = calls.enable(handed.on)
        self.handed = nil
        print(
            "Andarium: port forwarding handed over (\(handed.forwards.count) forwards, \(refused) not accepted, "
                + "\(notRemoved) of the runtime's not removed)")
    }

    /// Adds one forward to the runtime's list. With the network up (a hand-over
    /// that waited for a request of an earlier run) a forward that is on is
    /// refused when its port is held by another holder, and would be lost to
    /// the list: it is added off and then turned on, which the runtime commits
    /// with the bind's reason, for a check to try again. A forward the list
    /// itself refuses (a duplicate, no room, a port it cannot hold) is refused
    /// the same way.
    private func add(_ record: PortForwardRuntimeRecord) -> Bool {
        if calls.change(nil, record).result == 0 { return true }
        guard record.enabled else { return false }
        var off = record
        off.enabled = false
        guard calls.change(nil, off).result == 0 else { return false }
        if calls.change(off, record).result == 0 { return true }
        _ = calls.change(off, nil)
        return false
    }

    // MARK: Reading

    func portForwardStates() -> [UUID: PortForwardState] {
        var states: [UUID: PortForwardState] = [:]
        for status in calls.states() ?? [] {
            if let forward = book.forward(withID: status.record.id) { states[forward] = status.state }
        }
        return states
    }

    // MARK: Requests

    func requestPortForward(_ request: PortForwardRequest) async -> PortForwardOutcome {
        requestsOut += 1
        defer {
            requestsOut -= 1
            if requestsOut == 0, handed != nil { install() }
        }
        switch request.change {
        case .all(let on):
            let calls = calls
            let result = await waiting { calls.enable(on) }
            return PortForwardRuntimeAnswer.outcome(result: result, detail: nil, transport: .tcp)
        case .forward(let before, let after):
            return await change(before: before, after: after)
        }
    }

    private func change(before: PortForward?, after: PortForward?) async -> PortForwardOutcome {
        guard let target = after ?? before else { return .refused(.other(.tcp)) }
        // A forward the runtime does not hold (it did not accept it when the
        // run began) is added by the change that first concerns it; deleting
        // it has nothing to close.
        let held = before.flatMap { book.id(of: $0.id) }
        if before != nil, held == nil, after == nil { return .applied }
        let id = held ?? book.allocate()
        let old = held.flatMap { id in before.flatMap { PortForwardRuntimeRecord($0, id: id) } }
        let new = after.flatMap { PortForwardRuntimeRecord($0, id: id) }
        // A port the runtime cannot hold is refused as the runtime would.
        if (held != nil && old == nil) || (after != nil && new == nil) { return .refused(.other(target.transport)) }
        let calls = calls
        let answer = await waiting { calls.change(old, new) }
        let outcome = PortForwardRuntimeAnswer.outcome(
            result: answer.result, detail: answer.detail, transport: target.transport)
        guard outcome == .applied else { return outcome }
        if let after {
            book.bind(after.id, to: id)
        } else if let before {
            book.release(before.id)
        }
        // A committed change is applied whatever follows it: a narrowing waits for
        // its loopback bind, which the model asks for after it has saved the record.
        return .applied
    }

    // MARK: The return check

    func checkPortForwards() async -> Bool {
        let calls = calls
        let requests = requests
        return await withCheckedContinuation { continuation in
            // The pause's queue only orders the check after a resume that is still
            // in flight; the check waits on the requests' queue, so a quiesce or a
            // settle behind it never waits for the runtime's worker.
            effects.async {
                requests.async { continuation.resume(returning: calls.check() == 0) }
            }
        }
    }

    private func waiting<Answer: Sendable>(_ work: @escaping @Sendable () -> Answer) async -> Answer {
        await withCheckedContinuation { continuation in
            requests.async { continuation.resume(returning: work()) }
        }
    }
}
