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
    /// again, and a stalled worker holds it up to the runtime's bound. A change
    /// the end of the run or that bound interrupts is not decided: the runtime
    /// may hold the record changed or as it was.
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
    /// The forwards the runtime did not decide when the hand-over added them
    /// (the run ended, or the worker did not answer in its bound), as the record
    /// each is to be: the next check, or a request for the forward, finds what
    /// the runtime holds of each and finishes the add.
    private var undecided: [UUID: PortForwardRuntimeRecord] = [:]
    /// Numbers of records the runtime still holds off that the hand-over meant
    /// to remove (a refused forward's, whose delete did not go through), until
    /// a check removes them.
    private var leftOver: Set<UInt64> = []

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
    /// network up (`Held.add`), and an add the runtime does not decide is
    /// finished by the next check (`settleUndecided`).
    private func install() {
        guard let handed, requestsOut == 0, let held = calls.states() else { return }
        var notRemoved = 0
        for status in held where calls.change(status.record, nil).result != 0 { notRemoved += 1 }
        book.releaseAll()
        undecided = [:]
        leftOver = []
        var refused = 0
        for forward in handed.forwards.prefix(PortForwardLimits.maximumForwards) {
            // A forward is its identity: a second entry that carries one is not installed.
            guard book.id(of: forward.id) == nil else {
                refused += 1
                continue
            }
            let id = book.allocate()
            guard let record = PortForwardRuntimeRecord(forward, id: id) else {
                refused += 1
                continue
            }
            switch Held.add(record, calls) {
            case .held:
                book.bind(forward.id, to: id)
            case .undecided:
                book.bind(forward.id, to: id)
                undecided[forward.id] = record
            case .refused(let left):
                refused += 1
                if let left { leftOver.insert(left) }
            }
        }
        _ = calls.enable(handed.on)
        self.handed = nil
        print(
            "Andarium: port forwarding handed over (\(handed.forwards.count) forwards, \(refused) not accepted, "
                + "\(undecided.count) to settle, \(notRemoved) of the runtime's not removed)")
    }

    // MARK: Undecided adds

    /// Finishes what a hand-over left undecided, and removes what it left
    /// behind: for each, the record the runtime holds is read first, then the
    /// forward is added, turned on or forgotten as that record says. A forward
    /// that stays undecided is found again by the next check.
    private func settleUndecided() async {
        guard !undecided.isEmpty || !leftOver.isEmpty else { return }
        requestsOut += 1
        defer {
            requestsOut -= 1
            if requestsOut == 0, handed != nil { install() }
        }
        let forwards = undecided
        let removing = leftOver
        let calls = calls
        guard let answer = await waiting({ Held.settle(forwards, removing: removing, calls) }) else { return }
        leftOver.subtract(removing)
        leftOver.formUnion(answer.leftOver)
        for (forward, held) in answer.decided where undecided[forward]?.id == forwards[forward]?.id {
            switch held {
            case .held:
                undecided[forward] = nil
            case .undecided:
                break
            case .refused:
                undecided[forward] = nil
                book.release(forward)
            }
        }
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
        // A forward whose add the runtime has not decided is held off, or not at
        // all: it is settled first, so that the change is made on what is held.
        if let before, undecided[before.id] != nil { await settleUndecided() }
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
        await settleUndecided()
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

/// What one try to hold a forward in the runtime's list came to.
nonisolated private enum Held: Sendable {
    /// The runtime holds the forward as asked.
    case held
    /// The runtime refused it. `left` is the number of an off record whose
    /// delete the runtime did not accept either, which stays in its list.
    case refused(left: UInt64?)
    /// The end of the run or the runtime's bound came before the runtime
    /// decided: it may hold the forward off, on or not at all. Never a refusal.
    case undecided

    /// Adds one forward to the runtime's list. With the network up (a hand-over
    /// that waited for a request of an earlier run) a forward that is on is
    /// refused when its port is held by another holder, and would be lost to
    /// the list: it is added off and then turned on, which the runtime commits
    /// with the bind's reason, for a check to try again. A forward the list
    /// itself refuses (a duplicate, no room, a port it cannot hold) is refused
    /// the same way.
    static func add(_ record: PortForwardRuntimeRecord, _ calls: PortForwardingCalls) -> Held {
        let first = calls.change(nil, record).result
        if first == 0 { return .held }
        if interrupted(first) { return .undecided }
        guard record.enabled else { return .refused(left: nil) }
        var off = record
        off.enabled = false
        let added = calls.change(nil, off).result
        if interrupted(added) { return .undecided }
        guard added == 0 else { return .refused(left: nil) }
        return turnOn(off, to: record, calls)
    }

    /// The off record the runtime holds, turned on. A refusal removes it.
    private static func turnOn(
        _ off: PortForwardRuntimeRecord, to record: PortForwardRuntimeRecord, _ calls: PortForwardingCalls
    ) -> Held {
        let result = calls.change(off, record).result
        if result == 0 { return .held }
        if interrupted(result) { return .undecided }
        return .refused(left: calls.change(off, nil).result == 0 ? nil : record.id)
    }

    /// What the runtime holds of each forward that was undecided, read first
    /// and acted on: nothing held is added again, a record that is off is
    /// turned on, one that is on is done. The records of `removing` that the
    /// runtime still holds are removed. Nil when no runtime is loaded to say.
    static func settle(
        _ forwards: [UUID: PortForwardRuntimeRecord], removing: Set<UInt64>, _ calls: PortForwardingCalls
    ) -> (decided: [UUID: Held], leftOver: Set<UInt64>)? {
        guard let states = calls.states() else { return nil }
        let records = Dictionary(states.map { ($0.record.id, $0.record) }, uniquingKeysWith: { first, _ in first })
        var leftOver: Set<UInt64> = []
        for id in removing {
            if let record = records[id], calls.change(record, nil).result != 0 { leftOver.insert(id) }
        }
        var decided: [UUID: Held] = [:]
        for (forward, record) in forwards {
            let held: Held
            if let current = records[record.id] {
                held = current == record ? .held : turnOn(current, to: record, calls)
            } else {
                held = add(record, calls)
            }
            if case .refused(let left?) = held { leftOver.insert(left) }
            decided[forward] = held
        }
        return (decided, leftOver)
    }

    /// The runtime's answer is "not decided": the same as an expired request.
    private static func interrupted(_ result: Int32) -> Bool {
        PortForwardRuntimeAnswer.outcome(result: result, detail: nil, transport: .tcp) == .expired
    }
}
