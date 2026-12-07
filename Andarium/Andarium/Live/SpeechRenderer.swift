// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import AVFoundation
import Foundation
import Synchronization

@MainActor
final class SpeechRenderer: SpeechRendering {
    private nonisolated static let alternateAfterStop = true
    private let onMac: Bool
    private let alternate: Bool
    private var synthesizers: [AVSpeechSynthesizer?] = [nil, nil]
    private var voices: [AVSpeechSynthesisVoice] = []
    private var slot = 0
    private var afterStop = false
    private struct ActiveRender {
        let token: UInt64
        let callbacks: Callbacks
        let receive: @MainActor (UInt64, SpeechRenderEvent) -> Void
    }

    private var current: ActiveRender?

    init(onMac: Bool = ProcessInfo.processInfo.isiOSAppOnMac, alternate: Bool = alternateAfterStop) {
        self.onMac = onMac
        self.alternate = alternate
    }

    static func availableVoices() -> [SpeechVoice] {
        AVSpeechSynthesisVoice.speechVoices().map { voice in
            let quality: SpeechVoice.Quality
            switch voice.quality {
            case .premium: quality = .premium
            case .enhanced: quality = .enhanced
            default: quality = .standard
            }
            return SpeechVoice(identifier: voice.identifier, tag: voice.language, quality: quality,
                               personal: voice.voiceTraits.contains(.isPersonalVoice),
                               novelty: voice.voiceTraits.contains(.isNoveltyVoice))
        }
    }

    static func utterance(_ text: String, voice: AVSpeechSynthesisVoice, rate: SpeechRate) -> AVSpeechUtterance {
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = voice
        utterance.prefersAssistiveTechnologySettings = false
        utterance.rate = rate.apple == 1 ? AVSpeechUtteranceMaximumSpeechRate
            : max(AVSpeechUtteranceMinimumSpeechRate, rate.apple)
        utterance.pitchMultiplier = rate.pitch
        return utterance
    }

    static func configureAudioSession(onMac: Bool, set: (Bool) -> Void) {
        if !onMac { set(true) }
    }

    func render(_ text: String, voice: SpeechVoice, rate: SpeechRate, token: UInt64, room: SpeechPCMRoom?,
                submitted: @escaping @MainActor () -> Void,
                receive: @escaping @MainActor (UInt64, SpeechRenderEvent) -> Void) {
        guard current == nil,
              let selected = AVSpeechSynthesisVoice(identifier: voice.identifier),
              selected.voiceTraits.intersection([.isPersonalVoice, .isNoveltyVoice]).isEmpty
        else { receive(token, .failed); return }
        retain(selected)
        if afterStop, alternate { slot = 1 - slot }
        afterStop = false
        let slot = self.slot
        let synthesizer = synthesizer(at: slot)
        let callbacks = Callbacks(rate: rate, textUnits: text.utf16.count, room: room) { [weak self, weak synthesizer] event in
            guard let self else { return }
            switch event {
            case .lateAfterStop:
                if let synthesizer, self.synthesizers[slot] === synthesizer {
                    if self.slot == slot, let current = self.current {
                        current.callbacks.invalidate()
                        self.current = nil
                        self.synthesizers[slot] = nil
                        _ = synthesizer.stopSpeaking(at: .immediate)
                        current.receive(current.token, .failed)
                    } else {
                        self.synthesizers[slot] = nil
                    }
                    receive(token, event)
                }
            default:
                guard self.current?.token == token else { return }
                switch event {
                case .finished: self.current = nil
                case .failed, .truncated: self.stop(token: token)
                default: break
                }
                receive(token, event)
            }
        }
        current = ActiveRender(token: token, callbacks: callbacks, receive: receive)
        let utterance = Self.utterance(text, voice: selected, rate: rate)
        submitted()
        synthesizer.write(utterance, toBufferCallback: {
            callbacks.buffer($0)
        }, toMarkerCallback: {
            callbacks.markers($0)
        })
    }

    func firstBufferTime(token: UInt64) -> TimeInterval? {
        guard current?.token == token else { return nil }
        return current?.callbacks.firstBufferTime
    }

    func stop(token: UInt64) { stop(token: token, marksAfterStop: true) }

    func cancelPrewarm(token: UInt64) { stop(token: token, marksAfterStop: false) }

    private func stop(token: UInt64, marksAfterStop: Bool) {
        guard let current, current.token == token else { return }
        current.callbacks.invalidate(stoppedAt: SpeechClock.now())
        self.current = nil
        afterStop = marksAfterStop
        _ = synthesizers[slot]?.stopSpeaking(at: .immediate)
    }

    func replaceAfterStopTimeout() {
        if let current { stop(token: current.token) }
        synthesizers[slot] = nil
    }

    func retainVoices(_ identifiers: Set<String>) {
        voices.removeAll { !identifiers.contains($0.identifier) }
    }

    func release() {
        if let current { stop(token: current.token) }
        synthesizers = [nil, nil]
        voices.removeAll()
        afterStop = false
    }

    private func synthesizer(at slot: Int) -> AVSpeechSynthesizer {
        if let synth = synthesizers[slot] { return synth }
        let synth = AVSpeechSynthesizer()
        Self.configureAudioSession(onMac: onMac) { synth.usesApplicationAudioSession = $0 }
        synthesizers[slot] = synth
        return synth
    }

    private func retain(_ voice: AVSpeechSynthesisVoice) {
        voices.removeAll { $0.identifier == voice.identifier }
        voices.insert(voice, at: 0)
        if voices.count > 4 { voices.removeLast() }
    }
}

// Convert inside the buffer callback while Apple's buffer is valid. One drain
// carries the ordered results to the actor. A stopped callback can report
// one late buffer with its token, without retaining that buffer or any text.
private nonisolated final class Callbacks: Sendable {
    private struct State {
        var sourceFormat: (sampleRate: Double, bytesPerFrame: Int)?
        var pending: [SpeechRenderEvent] = []
        var pendingBytes = 0
        var scheduled = false
        var ended = false
        var invalidated = false
        var stoppedAt: TimeInterval?
        var lateReported = false
        var markerCount = 0
        var sourceFrames = 0
        var firstBufferTime: TimeInterval?
        var waitingMarkers: [(Int, Int, Int)] = []
    }

    private static let maxBytes = 2 * 1024 * 1024
    private let state = Mutex(State())
    private let processing = Mutex<SpeechPCM?>(nil)
    private let rate: SpeechRate
    private let textUnits: Int
    private let room: SpeechPCMRoom?
    private let receive: @MainActor @Sendable (SpeechRenderEvent) -> Void

    init(rate: SpeechRate, textUnits: Int, room: SpeechPCMRoom?, receive: @escaping @MainActor @Sendable (SpeechRenderEvent) -> Void) {
        self.rate = rate
        self.textUnits = textUnits
        self.room = room
        self.receive = receive
    }

    var firstBufferTime: TimeInterval? { state.withLock { $0.firstBufferTime } }

    func invalidate(stoppedAt: TimeInterval? = nil) {
        state.withLock {
            $0.invalidated = true
            $0.stoppedAt = stoppedAt
            room?.returnBytes($0.pendingBytes)
            $0.pending.removeAll()
            $0.waitingMarkers.removeAll()
            $0.pendingBytes = 0
        }
        _ = processing.withLockIfAvailable { $0 = nil }
    }

    func buffer(_ audio: AVAudioBuffer) {
        let now = SpeechClock.now()
        let schedule = processing.withLock { converter in
            let status = state.withLock { ($0.invalidated, $0.stoppedAt, $0.ended) }
            if status.0 {
                converter = nil
                guard let stoppedAt = status.1, now - stoppedAt > 1,
                      let pcm = audio as? AVAudioPCMBuffer, Self.nonSilent(pcm) else { return false }
                return state.withLock {
                    guard !$0.lateReported else { return false }
                    $0.lateReported = true
                    $0.pending.append(.lateAfterStop)
                    return needsDrain(&$0)
                }
            }
            guard !status.2 else { return false }
            do {
                guard let pcm = audio as? AVAudioPCMBuffer else { throw SpeechPCM.Failure.format }
                let ended = pcm.frameLength == 0
                let pending = state.withLock { state in
                    if state.firstBufferTime == nil, !ended, !state.invalidated {
                        noteFirstBuffer(pcm, at: now, state: &state)
                    }
                    return state.pendingBytes
                }
                if converter == nil, !ended { converter = try SpeechPCM(source: pcm.format, rate: rate.timePitch) }
                guard let current = converter else { throw SpeechPCM.Failure.format }
                let limit = room?.reserve(upTo: Self.maxBytes) ?? Self.maxBytes - pending
                var transferred = 0
                defer { room?.returnBytes(limit - transferred) }
                let output = try current.convert(pcm, limit: limit)
                return state.withLock { state in
                    guard !state.invalidated else { converter = nil; return false }
                    state.sourceFrames += Int(pcm.frameLength)
                    if !output.bytes.isEmpty {
                        transferred = output.bytes.count
                        state.pendingBytes += transferred
                        state.pending.append(.pcm(output.bytes, nonSilent: output.nonSilent, reserved: room != nil))
                    }
                    if output.truncated || ended {
                        converter = nil
                        finish(output.truncated ? .truncated : .finished, state: &state)
                    }
                    return needsDrain(&state)
                }
            } catch {
                converter = nil
                return state.withLock {
                    guard !$0.invalidated else { return false }
                    finish(.failed, state: &$0)
                    return needsDrain(&$0)
                }
            }
        }
        if schedule { scheduleDrain() }
    }

    private func noteFirstBuffer(_ pcm: AVAudioPCMBuffer, at time: TimeInterval, state: inout State) {
        state.firstBufferTime = time
        state.sourceFormat = (pcm.format.sampleRate, Int(pcm.format.streamDescription.pointee.mBytesPerFrame))
        state.pending.append(.firstBuffer(at: time))
        for (start, end, offset) in state.waitingMarkers {
            addMarker(start: start, end: end, offset: offset, to: &state)
        }
        state.waitingMarkers.removeAll()
    }

    func markers(_ markers: [AVSpeechSynthesisMarker]) {
        let schedule = state.withLock { state in
            guard !state.ended, !state.invalidated else { return false }
            for marker in markers where marker.mark == .word {
                guard state.markerCount < 2 * SpeechProtocol.maximumTextUnits else { break }
                state.markerCount += 1
                let start = marker.textRange.location
                let (end, overflow) = start.addingReportingOverflow(marker.textRange.length)
                guard !overflow, end > start, end <= textUnits else { continue }
                if state.sourceFormat == nil {
                    state.waitingMarkers.append((start, end, marker.byteSampleOffset))
                } else {
                    addMarker(start: start, end: end, offset: marker.byteSampleOffset, to: &state)
                }
            }
            return needsDrain(&state)
        }
        if schedule { scheduleDrain() }
    }

    private func addMarker(start: Int, end: Int, offset: Int, to state: inout State) {
        guard let format = state.sourceFormat else { return }
        // Apple's marker offset is relative to its associated PCM buffer.
        guard let sample = rate.markerSample(
            byteOffset: offset, bufferBase: state.sourceFrames,
            bytesPerFrame: format.bytesPerFrame, sampleRate: format.sampleRate)
        else { return }
        state.pending.append(.word(start: UInt32(start), end: UInt32(end), sample: sample))
    }

    private func finish(_ event: SpeechRenderEvent, state: inout State) {
        state.pending.append(event)
        state.ended = true
        state.waitingMarkers.removeAll()
    }

    private func needsDrain(_ state: inout State) -> Bool {
        guard !state.scheduled, !state.pending.isEmpty else { return false }
        state.scheduled = true
        return true
    }

    private func scheduleDrain() {
        Task { @MainActor in
            let events = state.withLock {
                let events = $0.pending
                $0.pending.removeAll()
                $0.pendingBytes = 0
                $0.scheduled = false
                return events
            }
            for event in events { receive(event) }
        }
    }

    private static func nonSilent(_ pcm: AVAudioPCMBuffer) -> Bool {
        let frames = Int(pcm.frameLength)
        guard frames > 0 else { return false }
        let channels = Int(pcm.format.channelCount)
        let stride = pcm.stride
        func contains<T>(_ data: UnsafePointer<UnsafeMutablePointer<T>>, audible: (T) -> Bool) -> Bool {
            for channel in 0..<channels {
                let samples = pcm.format.isInterleaved ? data[0].advanced(by: channel) : data[channel]
                for frame in 0..<frames where audible(samples[frame * stride]) { return true }
            }
            return false
        }
        if let samples = pcm.floatChannelData { return contains(samples) { abs($0) > 0.001 } }
        if let samples = pcm.int16ChannelData { return contains(samples) { $0.magnitude > 32 } }
        if let samples = pcm.int32ChannelData { return contains(samples) { $0.magnitude > 2_147_483 } }
        return false
    }
}
