// SPDX-License-Identifier: GPL-2.0-or-later
// Opt-in stage 2b proof. An isolated Simulator guest, with audio output null,
// pairs before and after reboot. The probe reports a digest of its captured PCM.

#if targetEnvironment(simulator)
import AndariumCore
import AndariumCoreTestSupport
import CryptoKit
import Foundation
import SwiftUI
import Testing
import UIKit
@testable import Andarium

@MainActor
struct SpeechGuestProofTests {
    private static let probePackage = "org.example.andarium.speechprobe"

    @Test(.enabled(if: ProcessInfo.processInfo.environment["ANDARIUM_SPEECH_PROOF_TESTS"] == "1"),
          .timeLimit(.minutes(25)))
    func heldRelayPairsAndRendersAcrossGuestRestart() async throws {
        let environment = ProcessInfo.processInfo.environment
        try #require(environment["KERNARIUM_AUDIO_OUTPUT"] == "null")
        try #require(environment["ANDARIUM_GUEST_INSTANCE"] == "speech-proof")
        try #require(environment["ANDARIUM_START"] == nil)
        let probe = try #require(environment["ANDARIUM_SPEECH_PROBE_APK"])
        let mode = try #require(environment["ANDARIUM_SPEECH_PROBE_MODE"])
        try #require(!mode.isEmpty && mode.utf8.allSatisfy {
            (97...122).contains($0) || (48...57).contains($0) || $0 == 45
        })
        let system = try #require(Bundle.main.resourceURL).appendingPathComponent(SystemFolder.name)
        let manifest = try Data(contentsOf: system.appendingPathComponent(SystemFolder.manifest))
        let metadata = try #require(JSONSerialization.jsonObject(with: manifest) as? [String: Any])
        try #require(metadata["acceptance"] as? String == "unsigned-proof")
        let directory = AppEntry.guestDirectory(instance: "speech-proof")
        // The runner supplies a fresh instance and reaps it after the test.
        try #require(!FileManager.default.fileExists(atPath: directory.appendingPathComponent(InstanceFiles.dataDisk).path))

        let entry = AppEntry.fromArguments()
        let model = entry.makeModel()
        let runtime = try #require(model.driver as? LiveRuntime)
        runtime.speechOffered = true
        let pcm = Data((0..<4096).flatMap { index -> [UInt8] in
            index.isMultiple(of: 2) ? [0x34, 0x12] : [0x78, 0x56]
        })
        let digest = SHA256.hash(data: pcm).map { String(format: "%02x", $0) }.joined()
        let renderer = FakeSpeechRenderer()
        var speechRenders = 0
        renderer.onRender = { [weak renderer] text, _, token in
            if text != "1." { speechRenders += 1 }
            let output = text == "1." ? Data([1, 0]) : pcm
            renderer?.emit(.pcm(output, nonSilent: true), token: token)
            renderer?.emit(.finished, token: token)
        }
        runtime.makeSpeech = { SpeechBridge(renderer: renderer, voiceList: { [FakeSpeechVoices.english] }) }

        let lease = try await HostWindow.take()
        defer { lease.give() }
        lease.window.rootViewController = UIHostingController(rootView: RootView(entry: entry).environment(model))
        model.create(Guest(cores: 2, memoryMiB: 1536, capacityGiB: 8))
        try await wait(.seconds(60)) { model.busy == nil && model.guest != nil && model.alert == nil }
        model.start(.normal)
        do {
            try await wait(.seconds(300)) { runtime.reachedBootCompleted }
            let operations = runtime.operations
            try await operations.installApk(at: URL(fileURLWithPath: probe), update: { _ in })
            let bridge = try #require(runtime.speech)
            let captured = try await probeRender(operations, mode: mode, digest: digest)
            try await wait(.seconds(10)) { bridge.generation != nil }
            let priorEpoch = try #require(bridge.connectionEpoch)
            let initialGeneration = try #require(bridge.generation)
            print("SPEECH_PROOF row 10 PASS: real engine paired generation=\(initialGeneration)")
            print("SPEECH_PROOF row 11 PASS: guest pcm_sha256=\(captured)")
            let stopped = try await operations.shell("am force-stop android.kernarium.speech", limit: .seconds(15))
            try #require(stopped.exitCode == 0)
            try await wait(.seconds(40)) {
                guard let epoch = bridge.connectionEpoch else { return false }
                return epoch > priorEpoch && bridge.generation == nil
            }
            let heldEpoch = try #require(bridge.connectionEpoch)
            let engine = try await operations.shell("pidof android.kernarium.speech", limit: .seconds(5))
            try #require(engine.exitCode == 1 && engine.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            try #require(bridge.connectionEpoch == heldEpoch && bridge.generation == nil)
            let previousRenders = speechRenders
            _ = try await probeRender(operations, mode: mode, digest: digest)
            try await wait(.seconds(10)) { bridge.generation != nil }
            try #require(bridge.connectionEpoch == heldEpoch)
            try #require(bridge.generation == UInt32(exactly: heldEpoch))
            let first = try #require(bridge.generation)
            try #require(speechRenders > previousRenders)
            print("SPEECH_PROOF row 13 PASS: engine absent, then paired on held epoch=\(heldEpoch)")

            _ = try? await operations.shell("svc power reboot", limit: .seconds(15))
            try await wait(.seconds(300)) {
                runtime.reachedBootCompleted && runtime.operations.run != operations.run && bridge.generation != first
            }
            _ = try await probeRender(runtime.operations, mode: mode, digest: digest)
            let second = try #require(bridge.generation)
            try #require(second > first)
            print("SPEECH_PROOF row 12 PASS: reboot paired generation=\(second) previous=\(first)")
        } catch {
            runtime.stopGuest()
            try? await wait(.seconds(120)) { !runtime.runActive }
            throw error
        }
        runtime.stopGuest()
        try await wait(.seconds(120)) { !runtime.runActive }
    }

    private func probeRender(_ operations: AdbGuestOperations, mode: String, digest: String) async throws -> String {
        let package = Self.probePackage
        let receipt = "/data/local/tmp/andarium-speech-proof-\(UUID().uuidString).txt"
        let probe = Task {
            try await operations.shell(
                "am instrument -w -r \(package)/.SpeechProbe > \(receipt) 2>&1", limit: .seconds(60))
        }
        defer { probe.cancel() }
        let command = "am broadcast -a \(package).COMMAND -p \(package)"
        do {
            _ = try await waitForReceipt(receipt, containing: "verdict=READY", operations)
            let sent = try await operations.shell("\(command) --es mode \(mode) --ei token 1", limit: .seconds(10))
            try #require(sent.exitCode == 0)
            let response = try await waitForReceipt(receipt, containing: "token=1", operations)
            try #require(response.contains("verdict=PASS"))
            let prefix = "INSTRUMENTATION_STATUS: pcm_sha256="
            let line = try #require(response.split(separator: "\n").first { $0.hasPrefix(prefix) })
            let captured = line.dropFirst(prefix.count).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            try #require(captured == digest)
            _ = try await operations.shell("\(command) --es mode close", limit: .seconds(10))
            let result = try await probe.value
            try #require(result.exitCode == 0)
            _ = try await operations.shell("rm -- \(receipt)", limit: .seconds(5))
            return captured
        } catch {
            _ = try? await operations.shell("\(command) --es mode close", limit: .seconds(5))
            _ = try? await operations.shell("rm -- \(receipt)", limit: .seconds(5))
            throw error
        }
    }

    private func waitForReceipt(_ path: String, containing marker: String,
                                _ operations: AdbGuestOperations) async throws -> String {
        let deadline = ContinuousClock.now + .seconds(20)
        while ContinuousClock.now < deadline {
            let result = try await operations.shell("cat \(path) 2>/dev/null", limit: .seconds(5))
            let messages = result.text.components(separatedBy: "INSTRUMENTATION_STATUS_CODE:")
            for message in messages.dropLast() where message.contains(marker) { return message }
            try await Task.sleep(for: .milliseconds(100))
        }
        Issue.record("The speech probe did not send the expected instrumentation status")
        throw CancellationError()
    }

    private func wait(_ limit: Duration, _ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + limit
        while !condition(), ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(100)) }
        try #require(condition())
    }
}
#endif
