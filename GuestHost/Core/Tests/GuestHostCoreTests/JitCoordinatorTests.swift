// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import Testing

@testable import GuestHostCore

private let shape = JitShape(memoryMiB: 4096, processorCount: 6)

/// The runtime's side as a test plays it.
@MainActor
private final class FakeDriver: JitDriver {
    var attached = false
    var fits = true
    var answer = JitAnswer.ready
    /// The preparation does not answer until `letGo`.
    var holds = false
    private(set) var asked: [(wanted: Bool, shape: JitShape)] = []
    private var held: CheckedContinuation<Void, Never>?

    func jitDebuggerAttached() -> Bool { attached }
    func jitMemoryFits(_ shape: JitShape) -> Bool { fits }

    func prepareJit(wanted: Bool, shape: JitShape) async -> JitAnswer {
        asked.append((wanted, shape))
        if holds { await withCheckedContinuation { held = $0 } }
        if answer == .noDebugger { attached = false }
        return answer
    }

    func letGo() {
        holds = false
        held?.resume()
        held = nil
    }
}

/// The application that owns the coordinator, as a test plays it.
@MainActor
private final class FakeHost: JitCoordinatorHost {
    var driver: FakeDriver?
    var guest: JitShape? = shape
    var home = true
    var active = true
    private(set) var timeouts = 0

    var jitDriver: (any JitDriver)? { driver }
    var jitGuestShape: JitShape? { guest }
    var jitHomeShowing: Bool { home }
    var jitHomeShowingWithGuest: Bool { home && guest != nil }
    var jitApplicationActive: Bool { active }
    func jitAnnounceTimeout() { timeouts += 1 }
}

/// The wait's clock: each sleep moves it on, so seconds take no time.
@MainActor
private final class Clock {
    var now: TimeInterval = 100
    var step: TimeInterval = 1
}

/// Every sentence the coordinator says.
@MainActor
private final class Lines {
    var all: [String] = []
}

/// A StikDebug that records what it was asked to open.
@MainActor
private final class FakeLink {
    var installed = true
    var opens = true
    private(set) var opened: [URL] = []

    var link: StikDebugLink {
        StikDebugLink(
            canOpen: { [self] in installed },
            open: { [self] url in
                opened.append(url)
                return opens
            },
            bundleIdentifier: { "com.example.app" },
            processIdentifier: { 4242 })
    }
}

@MainActor
private struct Rig {
    let coordinator: JitCoordinator
    let host: FakeHost
    let driver: FakeDriver
    let clock: Clock
    let lines: Lines
    let link: FakeLink

    init(
        available: Bool = true, policy: JitLaunchPolicy = .automatic, withDriver: Bool = true,
        step: TimeInterval = 1
    ) {
        let lines = Lines()
        coordinator = JitCoordinator(
            status: JitStatus(available: available, policy: policy), logPrefix: "App", engineName: "interpreter",
            fallbackLine: { $0.fallbackWhenNotUsed.map { "Started without JIT: \($0)" } })
        host = FakeHost()
        driver = FakeDriver()
        clock = Clock()
        clock.step = step
        link = FakeLink()
        self.lines = lines
        host.driver = withDriver ? driver : nil
        coordinator.host = host
        coordinator.stikDebug = link.link
        coordinator.log = { lines.all.append($0) }
        let clock = clock
        coordinator.waitClock = { clock.now }
        coordinator.waitSleep = { _ in
            clock.now += clock.step
            await Task.yield()
        }
    }
}

/// The preparation, the wait and the start, as an application drives them.
@MainActor
@Suite(.serialized)
struct JitCoordinatorTests {
    // MARK: The preparation

    @Test func nothingIsAskedOfADebuggerThatIsNotAttached() async {
        let rig = Rig()
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.isEmpty)
        #expect(rig.coordinator.currentStatus.state == .off)
    }

    @Test func anAttachedDebuggerIsAskedForTheGuestOnceAndThePreparationStands() async {
        let rig = Rig()
        rig.driver.attached = true
        rig.coordinator.prepareIfAttached(standard: shape)
        #expect(rig.coordinator.currentStatus.state == .preparing)
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.count == 1)
        #expect(rig.driver.asked.first?.wanted == true && rig.driver.asked.first?.shape == shape)
        #expect(rig.coordinator.currentStatus.state == .active)
        #expect(rig.coordinator.lastPrepareAnswer == .ready)
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.count == 1, "memory that is prepared is not asked for again")
    }

    @Test func aDebuggerThatLeftBeforeItServedLeavesNothingBehindAndIsAskedAgain() async {
        let rig = Rig()
        rig.driver.attached = true
        rig.driver.answer = .noDebugger
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        #expect(rig.coordinator.currentStatus.state == .off)
        rig.driver.attached = true
        rig.driver.answer = .ready
        rig.coordinator.prepareIfAttached()
        await rig.coordinator.waitForJit()
        #expect(rig.coordinator.currentStatus.state == .active)
        #expect(rig.driver.asked.count == 2)
    }

    @Test func aFailureStandsForTheProcess() async {
        let rig = Rig()
        rig.driver.attached = true
        rig.driver.answer = .failed
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        rig.coordinator.prepareIfAttached()
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.count == 1)
        #expect(rig.coordinator.currentStatus.state == .failed)
    }

    @Test func aGuestTheMemoryDoesNotHoldIsTheCardThatNeedsANewProcess() async {
        let rig = Rig()
        rig.driver.attached = true
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        rig.driver.fits = false
        #expect(rig.coordinator.currentStatus.state == .needsReopen)
        rig.driver.fits = true
        #expect(rig.coordinator.currentStatus.state == .active)
    }

    @Test func aLaunchThatKeepsTheEngineTellsAnAttachedDebuggerToLeave() async {
        let rig = Rig(policy: .forceGadgets)
        rig.driver.attached = true
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.count == 1)
        #expect(rig.driver.asked.first?.wanted == false)
    }

    @Test func whereTheJitIsNotAvailableNothingIsRead() async {
        let rig = Rig(available: false)
        rig.driver.attached = true
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        #expect(rig.driver.asked.isEmpty)
        #expect(!rig.coordinator.currentStatus.debuggerAttached)
    }

    // MARK: A start

    @Test func aStartWithoutADebuggerRunsWithoutTheJitAndSaysWhy() async {
        let rig = Rig()
        let usesJit = await rig.coordinator.startOnJit(shape)
        #expect(!usesJit)
        #expect(rig.lines.all == ["Started without JIT: noDebugger"])
        #expect(rig.coordinator.lastStartFallback == .noDebugger)
    }

    @Test func aStartThatFindsTheMemoryPreparedUsesTheJitAndSaysNothingOfAFallBack() async {
        let rig = Rig()
        rig.driver.attached = true
        rig.coordinator.prepareIfAttached(standard: shape)
        await rig.coordinator.waitForJit()
        let usesJit = await rig.coordinator.startOnJit(shape)
        #expect(usesJit)
        #expect(rig.lines.all.isEmpty)
        #expect(rig.coordinator.lastStartFallback == nil)
    }

    @Test func aStartAsksADebuggerThatAttachedWithoutASignAndWaitsForTheAnswer() async {
        let rig = Rig(step: 0)
        rig.driver.attached = true
        rig.driver.holds = true
        let start = Task { await rig.coordinator.startOnJit(shape) }
        for _ in 0..<100 where !rig.coordinator.preparingJit { await Task.yield() }
        #expect(rig.coordinator.preparingJit)
        rig.driver.letGo()
        #expect(await start.value)
        #expect(!rig.coordinator.preparingJit)
    }

    @Test func aStartWhereTheJitIsNotAvailableRunsWithoutItAndAsksNothing() async {
        let rig = Rig(available: false)
        rig.driver.attached = true
        let usesJit = await rig.coordinator.startOnJit(shape)
        #expect(!usesJit)
        #expect(rig.driver.asked.isEmpty)
        #expect(rig.lines.all == ["Started without JIT: unsupported"])
    }

    @Test func aStartThatKeepsTheEngineSaysWhy() async {
        let rig = Rig(policy: .forceGadgets)
        let usesJit = await rig.coordinator.startOnJit(shape)
        #expect(!usesJit)
        #expect(rig.lines.all == ["Started without JIT: disabled"])
    }

    // MARK: The bounded start

    @Test func aBoundedStartThatFindsNoDebuggerGoesOnWithTheReason() async {
        let rig = Rig()
        let result = await rig.coordinator.startOnJit(shape, boundSeconds: 60)
        #expect(result == .withoutJit(.noDebugger))
    }

    @Test func aBoundedStartThatFindsTheJitReadyUsesIt() async {
        let rig = Rig()
        rig.driver.attached = true
        let result = await rig.coordinator.startOnJit(shape, boundSeconds: 60)
        #expect(result == .jit)
    }

    @Test func aBoundedStartNeverWaitsLongerThanItsBound() async {
        let rig = Rig(step: 10)
        rig.driver.attached = true
        rig.driver.holds = true
        let before = rig.clock.now
        let result = await rig.coordinator.startOnJit(shape, boundSeconds: 60)
        #expect(result == .timedOut)
        #expect(rig.clock.now - before <= 70, "the wait's own clock says it ended within the bound")
        #expect(!rig.coordinator.preparingJit)
        // The preparation goes on and a later start finds its result.
        rig.driver.letGo()
        await rig.coordinator.waitForJit()
        let later = await rig.coordinator.startOnJit(shape, boundSeconds: 60)
        #expect(later == .jit)
    }

    // MARK: Home's call to StikDebug

    @Test func turnOnOpensStikDebugWithThisProcessAndTheDebuggerEndsTheWait() async {
        let rig = Rig()
        rig.coordinator.refresh()
        #expect(rig.coordinator.stikDebugOpenable && rig.coordinator.turnOnOffered)
        rig.coordinator.turnOn()
        #expect(rig.coordinator.currentStatus.state == .waiting)
        await Task.yield()
        #expect(
            rig.link.opened.map(\.absoluteString)
                == ["stikdebug://enable-jit?bundle-id=com.example.app&pid=4242&script-name=universal.js"])
        rig.driver.attached = true
        await rig.coordinator.waitForStikDebugCall()
        await rig.coordinator.waitForJit()
        #expect(rig.coordinator.currentStatus.state == .active)
        #expect(rig.host.timeouts == 0)
    }

    @Test func aWaitThatGetsNoDebuggerTimesOutOnceAndTheCallCanBeMadeAgain() async {
        let rig = Rig(step: 5)
        rig.coordinator.refresh()
        rig.coordinator.turnOn()
        await rig.coordinator.waitForStikDebugCall()
        #expect(rig.coordinator.currentStatus.state == .timedOut)
        #expect(rig.host.timeouts == 1)
        #expect(rig.coordinator.turnOnOffered)
        rig.coordinator.turnOn()
        #expect(rig.coordinator.currentStatus.state == .waiting)
        rig.coordinator.endStikDebugWait()
    }

    @Test func aCallThatTheSystemDoesNotOpenTimesOutAtOnce() async {
        let rig = Rig()
        rig.link.opens = false
        rig.coordinator.refresh()
        rig.coordinator.turnOn()
        for _ in 0..<50 where rig.coordinator.currentStatus.state == .waiting { await Task.yield() }
        #expect(rig.coordinator.currentStatus.state == .timedOut)
        #expect(rig.host.timeouts == 1)
    }

    @Test func aStartEndsTheWaitAndNothingIsOfferedWhereStikDebugCannotBeOpened() async {
        let rig = Rig()
        rig.coordinator.refresh()
        rig.coordinator.turnOn()
        rig.coordinator.endStikDebugWait()
        #expect(rig.coordinator.currentStatus.state == .off)
        rig.link.installed = false
        rig.coordinator.refresh()
        #expect(!rig.coordinator.stikDebugOpenable && !rig.coordinator.turnOnOffered)
        rig.coordinator.turnOn()
        #expect(rig.coordinator.currentStatus.state == .off)
    }

    @Test func theWaitPausesWhileTheApplicationIsNotTheActiveOne() async {
        let rig = Rig()
        rig.coordinator.refresh()
        rig.host.active = false
        rig.coordinator.turnOn()
        await Task.yield()
        let before = rig.clock.now
        rig.coordinator.settleStikDebugWait()
        await Task.yield()
        #expect(rig.clock.now == before, "nothing is read while the application is away")
        #expect(rig.coordinator.currentStatus.state == .waiting)
        rig.coordinator.endStikDebugWait()
    }

    // MARK: The console

    @Test func aSentenceIsThePrefixAColonAndTheSentenceOnOneLine() {
        #expect(
            JitCoordinator.consoleLine(prefix: "Deckarium", "Started without JIT: x") == "Deckarium: Started without JIT: x")
        let rig = Rig()
        #expect(rig.coordinator.logPrefix == "App")
    }
}
