// SPDX-License-Identifier: GPL-2.0-or-later
// Speech transport, offline qualification schedule and guarded default write.

import AndariumCore
import AndariumCoreTestSupport
import AVFoundation
import Darwin
import Foundation
import Synchronization
import Testing
@testable import Andarium

@MainActor
struct SpeechHostComponentsTests {
    @Test func connectionEpochFollowsAskabilityAndRestart() async throws {
        let guest = FakeSpeechGuest()
        var opened: [UInt64] = []
        var closed: [UInt64] = []
        var frames: [(UInt64, Data)] = []
        let connection = SpeechConnection(opener: guest) { event in
            switch event {
            case .attemptFailed: Issue.record("unexpected failed connection")
            case .opened(let epoch): opened.append(epoch)
            case .closed(let epoch): closed.append(epoch)
            case .frame(let epoch, let data): frames.append((epoch, data))
            }
        }
        connection.guestWillStart()
        #expect(guest.attempts == 0)
        connection.setAskable(true)
        defer { connection.guestDidStop() }
        try await until { opened.count == 1 }
        let first = try #require(opened.first)
        let peer = try #require(guest.takePeer())
        defer { Darwin.close(peer) }
        let hello = try SpeechProtocol.Frame(
            generation: 0, body: .helloGuest(major: 1, minor: 0, window: 32768)).encoded(direction: .toHost)
        try send(hello.prefix(5), to: peer)
        try send(hello.dropFirst(5), to: peer)
        try await until { frames.count == 1 }
        #expect(frames[0].0 == first)
        #expect(frames[0].1 == hello)

        connection.setAskable(false)
        #expect(closed == [first])
        connection.setAskable(true)
        try await until { opened.count == 2 }
        let second = opened[1]
        #expect(second > first)
        let newPeer = try #require(guest.takePeer())
        defer { Darwin.close(newPeer) }
        let reply = try SpeechProtocol.Frame(
            generation: 1, body: .helloHost(major: 1, minor: 0)).encoded(direction: .toGuest)
        connection.drop(epoch: first)
        connection.send(reply, epoch: first)
        connection.send(reply, epoch: second)
        var received = Data()
        try await until {
            var bytes = [UInt8](repeating: 0, count: 128)
            let count = recv(newPeer, &bytes, bytes.count, MSG_DONTWAIT)
            if count > 0 { received.append(contentsOf: bytes.prefix(count)) }
            return received.count >= reply.count
        }
        #expect(received == reply)

        connection.guestDidStop()
        #expect(closed == [first, second])
        connection.guestWillStart()
        try await until { opened.count == 3 }
        #expect(opened[2] > second)
    }

    @Test func emptyConnectionWaitsButAPartialFrameExpires() async throws {
        let guest = FakeSpeechGuest()
        var events: [SpeechStream.Event] = []
        let stream = SpeechStream(opener: guest) { events.append($0) }
        stream.open()
        defer { stream.close() }
        try await until { events.count == 1 }
        guard case .opened = events[0] else { Issue.record("stream did not open"); return }
        let peer = try #require(guest.takePeer())
        defer { Darwin.close(peer) }
        try await Task.sleep(for: .milliseconds(2100))
        #expect(events.count == 1)
        try send(incompleteFrame(), to: peer)
        let deadline = ContinuousClock.now + .seconds(3)
        while events.count == 1, ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(5))
        }
        try #require(events.count == 2)
        guard case .lost = events[1] else { Issue.record("partial frame did not expire"); return }
    }

    @Test func refusedConnectDoublesToThirtySeconds() async throws {
        let guest = FakeSpeechGuest(available: false)
        let waits = RetryDelays()
        let connection = SpeechConnection(opener: guest, sleep: { try await waits.delay($0) }) { _ in }
        connection.setAskable(true)
        connection.guestWillStart()
        defer { connection.guestDidStop() }
        for (index, delay) in [1, 2, 4, 8, 16, 30, 30].enumerated() {
            let found = try await waits.waitFor(index + 1)
            #expect(found == .seconds(delay))
            #expect(guest.attempts == index + 1)
            await waits.advance()
        }
    }

    @Test func connectorUsesTheGoldenPortAndBoundedOpen() throws {
        let requested = Mutex<(UInt32, UInt32)?>(nil)
        let connector = SpeechConnector(connect: { port, wait in
            requested.withLock { $0 = (port, wait) }
            return -ECONNREFUSED
        })
        let line = try #require(goldenFixture().split(separator: "\n").first { $0.hasPrefix("const port ") })
        let port = try #require(line.split(separator: " ").last.flatMap { UInt32($0) })
        #expect(throws: POSIXError(.ECONNREFUSED)) { try connector.openStream() }
        let actual = try #require(requested.withLock { $0 })
        #expect(actual.0 == port)
        #expect(actual.1 == 250)
    }

    @Test func blockedSocketWriterClosesAfterItsDeadline() async throws {
        let guest = FakeSpeechGuest()
        var opened = false
        var lost = false
        let stream = SpeechStream(opener: SmallSendBuffer(guest: guest)) { event in
            if case .opened = event { opened = true }
            if case .lost = event { lost = true }
        }
        stream.open()
        defer { stream.close() }
        try await until { opened }
        let peer = try #require(guest.takePeer())
        defer { Darwin.close(peer) }
        stream.send(Data(repeating: 0x3c, count: 32 * 1024))
        #expect(!lost)
        let deadline = ContinuousClock.now + .seconds(3)
        while !lost && ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        #expect(lost)
    }

    @Test func oversizedPendingWriteClosesTheSocketImmediately() async throws {
        let guest = FakeSpeechGuest()
        var opened = false
        var lost = false
        let stream = SpeechStream(opener: SmallSendBuffer(guest: guest)) { event in
            if case .opened = event { opened = true }
            if case .lost = event { lost = true }
        }
        stream.open()
        defer { stream.close() }
        try await until { opened }
        let peer = try #require(guest.takePeer())
        defer { Darwin.close(peer) }
        stream.send(Data(count: 64 * 1024 + 1))
        #expect(lost)
    }

    @Test func warmClassFollowsRendererFailureAndEviction() async throws {
        var seen = Set<String>()
        var voices: [SpeechVoice] = []
        for voice in SpeechRenderer.availableVoices() where voice.eligible {
            guard seen.insert(voice.identifier).inserted,
                  AVSpeechSynthesisVoice(identifier: voice.identifier) != nil else { continue }
            voices.append(voice)
            if voices.count == 5 { break }
        }
        try #require(voices.count == 5)
        var made: [ControlledSpeechSynthesizer] = []
        let renderer = SpeechRenderer(makeSynthesizer: {
            let synth = ControlledSpeechSynthesizer()
            made.append(synth)
            return synth
        })
        defer { renderer.release() }
        let rate = SpeechRate(rate: 100, pitch: 100)
        var failed = false
        var finished = false
        func render(_ token: UInt64) {
            renderer.render("Test.", rate: rate, token: token, room: nil, submitted: {}) { _, event in
                if case .failed = event { failed = true }
                if case .finished = event { finished = true }
            }
        }
        #expect(renderer.prepare(voice: voices[0], token: 1, prewarm: false) == .cold)
        render(1)
        try made[0].emit(write: 0, frames: 64)
        try made[0].emit(write: 0, frames: 0)
        try await until { finished }
        #expect(renderer.prepare(voice: voices[0], token: 2, prewarm: false) == .warm)
        render(2)
        try made[0].emit(write: 1, frames: 0)
        try await until { failed }
        #expect(renderer.prepare(voice: voices[0], token: 3, prewarm: false) == .afterStop)
        renderer.stop(token: 3)
        renderer.replaceAfterStopTimeout(token: 2)
        #expect(renderer.prepare(voice: voices[0], token: 4, prewarm: false) == .coldAfterStop)
        render(4)
        try #require(made.count == 2)
        finished = false
        try made[1].emit(write: 0, frames: 64)
        try made[1].emit(write: 0, frames: 0)
        try await until { finished }
        for (index, voice) in voices.dropFirst().enumerated() {
            let token = UInt64(index + 5)
            #expect(renderer.prepare(voice: voice, token: token, prewarm: false) == (index == 0 ? .cold : .coldAfterStop))
            render(token)
            renderer.stop(token: token)
        }
        #expect(renderer.prepare(voice: voices[0], token: 9, prewarm: false) == .coldAfterStop)
    }

    @Test func rendererInventoryIncludesSystemVoiceTagsAndTraits() {
        let system = AVSpeechSynthesisVoice.speechVoices()
        let inventory = SpeechRenderer.availableVoices()
        #expect(inventory.count == system.count)
        for voice in system {
            let traits = voice.voiceTraits
            let eligible = traits.intersection([.isPersonalVoice, .isNoveltyVoice]).isEmpty
            let listed = inventory.first { $0.identifier == voice.identifier }
            #expect(listed?.tag == voice.language)
            #expect(listed?.eligible == eligible)
        }
    }

    @Test(arguments: [false, true])
    func markerSamplesFollowTheAssociatedBuffer(utteranceRelative: Bool) async throws {
        let voice = try #require(SpeechRenderer.availableVoices().first { $0.eligible && $0.tag == "en-US" })
        let synth = ControlledSpeechSynthesizer()
        let renderer = SpeechRenderer(makeSynthesizer: { synth })
        let rate = SpeechRate(rate: 100, pitch: 100)
        var observed: [UInt32] = []
        var finished = false
        defer { renderer.release() }
        try #require(renderer.prepare(voice: voice, token: 1, prewarm: false) == .cold)
        renderer.render("One two three", rate: rate, token: 1, room: nil, submitted: {}) { _, event in
            if case .word(_, _, let sample) = event { observed.append(sample) }
            if case .finished = event { finished = true }
        }
        try synth.emit(write: 0, frames: 64)
        synth.word(write: 0, start: 0, offset: utteranceRelative ? 0 : 8)
        try synth.emit(write: 0, frames: 64)
        synth.word(write: 0, start: 4, offset: utteranceRelative ? 300 : 16)
        try synth.emit(write: 0, frames: 64)
        synth.word(write: 0, start: 8, offset: utteranceRelative ? 400 : 18)
        try synth.emit(write: 0, frames: 64)
        try synth.emit(write: 0, frames: 0)
        try await until { finished }
        #expect(observed == (utteranceRelative ? [0, 150, 200] : [68, 136, 201]))
    }

    @Test func silentCheckRunsOnlyAtIdleForegroundHome() async throws {
        let suite = "SpeechHostComponentsTests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let version = SpeechSilentCheck.Version(app: "test", os: "test")
        let clock = FakeSpeechClock()
        let renderer = FakeSpeechRenderer()
        let check = SpeechCheckRunner(version: version, defaults: defaults, makeRenderer: { renderer },
                                      voiceList: { FakeSpeechVoices.all }, now: { clock.now })
        check.update(home: false, runActive: false, foreground: true, thermal: .nominal)
        check.update(home: true, runActive: true, foreground: true, thermal: .nominal)
        check.update(home: true, runActive: false, foreground: false, thermal: .nominal)
        check.update(home: true, runActive: false, foreground: true, thermal: .serious)
        #expect(renderer.tokens.isEmpty)
        check.update(home: true, runActive: false, foreground: true, thermal: .fair)
        for index in 1...21 {
            try await until { renderer.tokens.count == index }
            clock.now += 0.05
            renderer.emit(.pcm(Data([0x7f, 0x7f]), nonSilent: true))
        }
        try await until { check.passed }
        #expect(renderer.releases == 1)
        #expect(renderer.selected.allSatisfy { $0.quality != .enhanced })
        #expect(renderer.tokens == renderer.stopped)
        #expect(SpeechSilentCheck.result(for: version, defaults: defaults)?.tries == 1)

        let next = SpeechSilentCheck.Version(app: "test-next", os: "test")
        let interrupted = SpeechCheckRunner(version: next, defaults: defaults, makeRenderer: { renderer },
                                            voiceList: { FakeSpeechVoices.all }, now: { clock.now })
        interrupted.update(home: true, runActive: false, foreground: true, thermal: .nominal)
        interrupted.update(home: true, runActive: true, foreground: true, thermal: .nominal)
        #expect(renderer.releases == 2)
        #expect(SpeechSilentCheck.result(for: next, defaults: defaults) == nil)
    }

    @Test func defaultWriteRequiresUnsetAndKeepsInstanceMarker() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let writer = SpeechDefaultWriter()
        var commands: [String] = []
        var setting = "other.engine\n"
        func shell(_ command: String, _: Duration) -> ShellResult {
            commands.append(command)
            return ShellResult(stdout: Data(setting.utf8), exitCode: 0)
        }
        await writer.apply(in: directory, offered: true, passed: true, canAskGuest: { true }, shell: shell)
        #expect(commands.isEmpty)
        await writer.apply(in: directory, offered: true, passed: true, enabled: true, canAskGuest: { true }, shell: shell)
        #expect(commands == [SpeechDefaultWrite.read])
        setting = "null\n"
        await writer.apply(in: directory, offered: true, passed: true, enabled: true, canAskGuest: { true }, shell: shell)
        let expected = [SpeechDefaultWrite.read, SpeechDefaultWrite.read, SpeechDefaultWrite.write]
        #expect(commands == expected)
        await SpeechDefaultWriter().apply(in: directory, offered: true, passed: true, enabled: true,
                                          canAskGuest: { true }, shell: shell)
        #expect(commands == expected)
    }

    @Test func selectedVoiceIsNamedAndMacLeavesTheAudioSessionPropertyAlone() throws {
        var assigned: [Bool] = []
        SpeechRenderer.configureAudioSession(onMac: true) { assigned.append($0) }
        #expect(assigned.isEmpty)
        SpeechRenderer.configureAudioSession(onMac: false) { assigned.append($0) }
        #expect(assigned == [true])

        // Building an utterance exercises the adapter without synthesizing it.
        let voice = try #require(AVSpeechSynthesisVoice.speechVoices().first)
        let utterance = SpeechRenderer.utterance("Synthetic phrase.", voice: voice, rate: SpeechRate(rate: 100, pitch: 100))
        #expect(utterance.voice?.identifier == voice.identifier)
        #expect(!utterance.prefersAssistiveTechnologySettings)
    }

    private func until(_ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + .seconds(2)
        while !condition(), ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        try #require(condition())
    }

    private func goldenFixture() throws -> String {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<3 { url.deleteLastPathComponent() }
        url.append(path: "tests/unit/andarium/fixtures/speech-golden-frames.txt")
        return try String(contentsOf: url, encoding: .utf8)
    }

    private func incompleteFrame() throws -> Data {
        let fixture = try goldenFixture()
        let line = try #require(fixture.split(separator: "\n").first {
            $0.hasPrefix("reject speak_incomplete by=host reason=deadline: ")
        })
        let hex = Array(try #require(line.split(separator: " ").last).utf8)
        try #require(hex.count.isMultiple(of: 2))
        return try Data(stride(from: 0, to: hex.count, by: 2).map { start in
            try #require(UInt8(String(decoding: hex[start..<(start + 2)], as: UTF8.self), radix: 16))
        })
    }

    private func send(_ data: Data, to peer: Int32) throws {
        let count = data.withUnsafeBytes { Darwin.send(peer, $0.baseAddress, $0.count, MSG_DONTWAIT) }
        try #require(count == data.count)
    }
}

private nonisolated struct SmallSendBuffer: GuestStreamOpener {
    let guest: FakeSpeechGuest

    func openStream() throws -> Int32 {
        let socket = try guest.openStream()
        var size: Int32 = 1024
        guard setsockopt(socket, SOL_SOCKET, SO_SNDBUF, &size, socklen_t(MemoryLayout<Int32>.size)) == 0 else {
            Darwin.close(socket)
            throw POSIXError(.EIO)
        }
        return socket
    }
}

@MainActor
final class ControlledSpeechSynthesizer: SpeechSynthesizing {
    private(set) var writes: [@Sendable (AVAudioBuffer) -> Void] = []
    private var markerCallbacks: [@Sendable ([AVSpeechSynthesisMarker]) -> Void] = []
    private(set) var stops = 0

    func write(_ utterance: AVSpeechUtterance, buffer: @escaping @Sendable (AVAudioBuffer) -> Void,
               markers: @escaping @Sendable ([AVSpeechSynthesisMarker]) -> Void) {
        writes.append(buffer)
        markerCallbacks.append(markers)
    }

    func stop() { stops += 1 }

    func word(write: Int, start: Int, offset: Int) {
        markerCallbacks[write]([AVSpeechSynthesisMarker(wordRange: NSRange(location: start, length: 3),
                                                        atByteSampleOffset: offset)])
    }

    func emit(write: Int, frames: AVAudioFrameCount) throws {
        let format = try #require(AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 22050,
                                                  channels: 1, interleaved: false))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: max(frames, 1)))
        buffer.frameLength = frames
        let samples = try #require(buffer.int16ChannelData)
        for frame in 0..<Int(frames) { samples[0][frame] = 1234 }
        writes[write](buffer)
    }
}

/// The assertion reads each scheduled delay before letting it elapse. There
/// is no wall-clock backoff and a cancelled retry never waits past the test.
private actor RetryDelays {
    private var delays: [Duration] = []
    private var permits = 0

    func delay(_ duration: Duration) async throws {
        delays.append(duration)
        let needed = delays.count
        let deadline = ContinuousClock.now + .seconds(2)
        while permits < needed, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        guard permits >= needed else { throw CancellationError() }
    }

    func advance() { permits += 1 }

    func waitFor(_ count: Int) async throws -> Duration {
        let deadline = ContinuousClock.now + .seconds(2)
        while delays.count < count, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        try #require(delays.count >= count)
        return delays[count - 1]
    }
}
