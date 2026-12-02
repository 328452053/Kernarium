// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation
import GuestHostCore
import Testing
@testable import Andarium

/// A stand-in for the runtime's sync that records what the fake adbd had been
/// told at the moment it was asked, so that a test says not only that the guest
/// was asked to write its storage back but after what.
private nonisolated final class SyncRecorder: @unchecked Sendable {
    /// What the guest had received when a sync was requested.
    struct Moment {
        var committedSessions: Int
        var installedBytes: UInt64
        var copiedFiles: Int
        var movedIntoPlace: Bool
    }

    private let lock = NSLock()
    private let adbd: DiscardingAdbd
    private var moments: [Moment] = []
    private var lines: [String] = []
    private var answer: GuestSettle

    init(adbd: DiscardingAdbd, answer: GuestSettle = GuestSettle(unflushed: 0, storage: .confirmed, suspension: .notAsked)) {
        self.adbd = adbd
        self.answer = answer
    }

    var requests: [Moment] { lock.withLock { moments } }
    var logged: [String] { lock.withLock { lines } }

    /// The write-back an operation of the test is given.
    var writeBack: GuestWriteBack {
        GuestWriteBack(
            settle: { [self] in
                let moment = Moment(
                    committedSessions: adbd.committedSessions.count, installedBytes: adbd.installBytes,
                    copiedFiles: adbd.syncedFiles.count,
                    movedIntoPlace: adbd.shellCommands.contains { $0.contains("mv ") })
                return lock.withLock {
                    moments.append(moment)
                    return answer
                }
            },
            log: { [self] line in lock.withLock { lines.append(line) } })
    }
}

private func bytes(_ seed: Int, count: Int = 100_003) -> Data {
    var data = Data(count: count)
    for index in 0..<count { data[index] = UInt8(truncatingIfNeeded: index &* (seed &* 2 &+ 31) &+ index >> 8 &+ seed) }
    return data
}

private func temporaryFile(_ data: Data, name: String) throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString)-\(name)")
    try data.write(to: url)
    return url
}

/// What every install and import in Andarium asks of the guest once it has put
/// something there: to write its storage back (`GuestWriteBack`), after the
/// guest's own answer and never when the action failed, with the outcome of
/// the request changing nothing about the action's. Against the fake adbd
/// (`DiscardingAdbd`), with the runtime's sync replaced by a recording one.
@Suite(.serialized)
struct GuestWriteBackTests {
    private static let package = "com.example.game"
    private static let obbName = "main.12.com.example.game.obb"
    private static let folder = GuestFilePath.root + "/Download"

    private func guest(on adbd: DiscardingAdbd, writeBack: GuestWriteBack) throws -> AdbGuestOperations {
        AdbGuestOperations(
            identity: try throwawayIdentity(), clock: GuestRunClock(), device: "iPad", connector: adbd,
            hostFree: { .max }, run: GuestRunMark.random(), writeBack: writeBack)
    }

    private func outcome<T>(_ work: () async throws -> T) async -> Result<T, Error> {
        do { return .success(try await work()) } catch { return .failure(error) }
    }

    private func apks() throws -> URL {
        try ContainerFixture.write(
            [ContainerEntry("base.apk", bytes(1)), ContainerEntry("split_config.xxhdpi.apk", bytes(2))], name: "Parts.apks")
    }

    private func xapk() throws -> URL {
        let obb = "Android/obb/\(Self.package)/\(Self.obbName)"
        return try ContainerFixture.write([
            ContainerEntry("manifest.json", Data(#"""
            {"xapk_version":2,"package_name":"\#(Self.package)","split_apks":[{"file":"base.apk","id":"base"}],
            "expansions":[{"file":"\#(obb)","install_location":"EXTERNAL_STORAGE","install_path":"\#(obb)"}]}
            """#.utf8)),
            ContainerEntry("base.apk", bytes(1)), ContainerEntry(obb, bytes(11, count: 20_011)),
        ], name: "Game.xapk")
    }

    private func ledger() -> (ledger: PartialSweepLedger, directory: URL) {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("write-back-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        return (PartialSweepLedger(directory: directory), directory)
    }

    // MARK: Installs

    @Test func anApkIsFollowedByOneRequestAfterThePackageManagerAnswers() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        let apk = bytes(3, count: 300_001)
        let url = try temporaryFile(apk, name: "Gears.apk")
        defer { try? FileManager.default.removeItem(at: url) }
        let result = try await guest(on: adbd, writeBack: recorder.writeBack).installApk(at: url, update: { _ in })
        #expect(result == .installed)
        let requests = recorder.requests
        #expect(requests.count == 1)
        // The whole file had been taken, and the answer given, when the guest was asked.
        #expect(requests.first?.installedBytes == UInt64(apk.count))
        #expect(recorder.logged == ["guest storage settled on install"])
    }

    @Test func anApkUnderAContainerNameIsFollowedByOneRequestToo() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        // An archive that is the app itself, as a plain APK is, under a container's name.
        let url = try ContainerFixture.write(
            [ContainerEntry("AndroidManifest.xml", Data([1])), ContainerEntry("classes.dex", bytes(4))], name: "Plain.apks")
        defer { try? FileManager.default.removeItem(at: url) }
        let size = try #require(try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int)
        let result = try await guest(on: adbd, writeBack: recorder.writeBack).installApk(at: url, update: { _ in })
        #expect(result == .installed)
        #expect(adbd.committedSessions.isEmpty)
        #expect(recorder.requests.count == 1)
        #expect(recorder.requests.first?.installedBytes == UInt64(size))
    }

    @Test func aRefusedApkAsksForNoRequest() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        adbd.installOutput = "Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE: Not enough space]\n"
        let recorder = SyncRecorder(adbd: adbd)
        let url = try temporaryFile(bytes(3), name: "Gears.apk")
        defer { try? FileManager.default.removeItem(at: url) }
        let result = await outcome { try await guest(on: adbd, writeBack: recorder.writeBack).installApk(at: url, update: { _ in }) }
        guard case .failure = result else {
            Issue.record("installed")
            return
        }
        #expect(recorder.requests.isEmpty)
    }

    @Test func anAppInPartsIsFollowedByOneRequestAfterTheCommitAnswers() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        let url = try apks()
        defer { try? FileManager.default.removeItem(at: url) }
        let result = try await guest(on: adbd, writeBack: recorder.writeBack).installApk(at: url, update: { _ in })
        #expect(result == .installed)
        #expect(recorder.requests.count == 1)
        #expect(recorder.requests.first?.committedSessions == 1)
        #expect(recorder.logged == ["guest storage settled on install"])
    }

    @Test func aRefusedCommitAsksForNoRequest() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        adbd.commitOutputs = ["Failure [INSTALL_FAILED_VERSION_DOWNGRADE: Downgrade detected]\n"]
        let recorder = SyncRecorder(adbd: adbd)
        let url = try apks()
        defer { try? FileManager.default.removeItem(at: url) }
        let result = await outcome { try await guest(on: adbd, writeBack: recorder.writeBack).installApk(at: url, update: { _ in }) }
        guard case .failure = result else {
            Issue.record("installed")
            return
        }
        #expect(recorder.requests.isEmpty)
    }

    @Test func anAppWithDataIsAskedOnceWhenInstalledAndOnceWhenItsDataIsInPlace() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        let url = try xapk()
        defer { try? FileManager.default.removeItem(at: url) }
        let held = ledger()
        defer { try? FileManager.default.removeItem(at: held.directory) }
        let result = try await guest(on: adbd, writeBack: recorder.writeBack)
            .installApk(at: url, partials: held.ledger, update: { _ in })
        #expect(result == .installed)
        let requests = recorder.requests
        #expect(requests.count == 2)
        // The first does not wait for the data: it follows the commit, with nothing copied yet.
        #expect(requests.first?.committedSessions == 1 && requests.first?.copiedFiles == 0 && requests.first?.movedIntoPlace == false)
        // The second follows the file's move to its name.
        #expect(requests.last?.copiedFiles == 1 && requests.last?.movedIntoPlace == true)
    }

    @Test func aDataCopyThatFailsIsStillFollowedByARequestForWhatIsInPlace() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        adbd.syncFailure = "no space left on device"
        let recorder = SyncRecorder(adbd: adbd)
        let url = try xapk()
        defer { try? FileManager.default.removeItem(at: url) }
        let held = ledger()
        defer { try? FileManager.default.removeItem(at: held.directory) }
        let result = try await guest(on: adbd, writeBack: recorder.writeBack)
            .installApk(at: url, partials: held.ledger, update: { _ in })
        #expect(result == .installedWithoutData)
        #expect(recorder.requests.count == 2)
    }

    @Test func theMagiskApkIsFollowedByOneRequest() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        let url = try temporaryFile(bytes(5), name: "Magisk.apk")
        defer { try? FileManager.default.removeItem(at: url) }
        try await guest(on: adbd, writeBack: recorder.writeBack).installReleaseApk(
            name: "Magisk.apk", open: { try FileChunkReader(contentsOf: url, capacity: ApkInstallOperation.chunkBytes) },
            update: { _ in })
        #expect(recorder.requests.count == 1)
        #expect(recorder.requests.first?.installedBytes == UInt64(bytes(5).count))
    }

    // MARK: Imports

    private func pick(_ url: URL, name: String) -> FilePick {
        FilePick(url: url, name: name, size: UInt64((try? Data(contentsOf: url).count) ?? 0))
    }

    @Test func anImportIsFollowedByOneRequestOnceTheFileHasItsName() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        let recorder = SyncRecorder(adbd: adbd)
        let url = try temporaryFile(bytes(6, count: 200_001), name: "notes.bin")
        defer { try? FileManager.default.removeItem(at: url) }
        let held = ledger()
        defer { try? FileManager.default.removeItem(at: held.directory) }
        try await guest(on: adbd, writeBack: recorder.writeBack).upload(
            pick(url, name: "notes.bin"), to: Self.folder + "/notes.bin", replacing: false, partials: held.ledger,
            progress: { _, _ in })
        let requests = recorder.requests
        #expect(requests.count == 1)
        #expect(requests.first?.copiedFiles == 1 && requests.first?.movedIntoPlace == true)
        #expect(recorder.logged == ["guest storage settled on import"])
    }

    @Test func aFailedImportAsksForNoRequest() async throws {
        let adbd = DiscardingAdbd()
        defer { adbd.shutdown() }
        adbd.syncFailure = "no space left on device"
        let recorder = SyncRecorder(adbd: adbd)
        let url = try temporaryFile(bytes(6), name: "notes.bin")
        defer { try? FileManager.default.removeItem(at: url) }
        let held = ledger()
        defer { try? FileManager.default.removeItem(at: held.directory) }
        let result = await outcome {
            try await guest(on: adbd, writeBack: recorder.writeBack).upload(
                pick(url, name: "notes.bin"), to: Self.folder + "/notes.bin", replacing: false, partials: held.ledger,
                progress: { _, _ in })
        }
        guard case .failure = result else {
            Issue.record("imported")
            return
        }
        #expect(recorder.requests.isEmpty)
    }

    // MARK: A request that does not succeed

    private static let unsettled: [GuestSettle] = [
        GuestSettle(unflushed: 0, storage: .notReported, suspension: .notAsked),
        GuestSettle(unflushed: 0, storage: .unconfirmed, suspension: .notAsked),
        GuestSettle(unflushed: 0, storage: .refused, suspension: .notAsked),
        GuestSettle(unflushed: 0, storage: .unreachable, suspension: .notAsked),
        GuestSettle(unflushed: 2, storage: .confirmed, suspension: .notAsked),
        GuestSettle(unflushed: -1, storage: .notReported, suspension: .notAsked),
    ]

    @Test func aRequestTheGuestDoesNotConfirmChangesNoInstallOrImport() async throws {
        for answer in Self.unsettled {
            let adbd = DiscardingAdbd()
            defer { adbd.shutdown() }
            let recorder = SyncRecorder(adbd: adbd, answer: answer)
            let held = ledger()
            defer { try? FileManager.default.removeItem(at: held.directory) }
            let operations = try guest(on: adbd, writeBack: recorder.writeBack)

            let plain = try temporaryFile(bytes(3), name: "Gears.apk")
            defer { try? FileManager.default.removeItem(at: plain) }
            #expect(try await operations.installApk(at: plain, update: { _ in }) == .installed, "\(answer)")

            let parts = try apks()
            defer { try? FileManager.default.removeItem(at: parts) }
            #expect(try await operations.installApk(at: parts, update: { _ in }) == .installed, "\(answer)")

            let withData = try xapk()
            defer { try? FileManager.default.removeItem(at: withData) }
            #expect(try await operations.installApk(at: withData, partials: held.ledger, update: { _ in }) == .installed, "\(answer)")

            let file = try temporaryFile(bytes(6), name: "notes.bin")
            defer { try? FileManager.default.removeItem(at: file) }
            try await operations.upload(
                pick(file, name: "notes.bin"), to: Self.folder + "/notes.bin", replacing: false, partials: held.ledger,
                progress: { _, _ in })

            // Four actions, five requests (the data's has its own); each is in the log and none threw.
            #expect(recorder.requests.count == 5, "\(answer)")
            #expect(recorder.logged.count == 5 && recorder.logged.allSatisfy { !$0.hasPrefix("guest storage settled") }, "\(answer)")
        }
    }
}
