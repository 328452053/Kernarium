// SPDX-License-Identifier: GPL-2.0-or-later

import Foundation
import SwiftUI
import UIKit

// MARK: Profiles

/// Several Androids in one copy of Andarium. "Default" is the guest Andarium
/// always had, in `Library/Guest/`, which this never moves or changes; each
/// further one lives in `Library/Guests/<name>/` with a data disk, settings,
/// snapshots, adb key and app list of its own. One process runs one guest, so
/// a switch is stored and takes effect when Andarium is opened again.
enum GuestProfiles {
    static let defaultName = "Default"
    static let selectedKey = "selectedGuestProfile"
    static let maximumLength = 24

    /// The profile this process runs, nil for Default; set once at launch.
    static var running: String?
    /// False for a harness launch's isolated instance, which has no switcher.
    static var switchable = true
    /// Deletes a profile's adb key; the live application installs it.
    static var forgetKey: ((String) -> Void)?

    static func displayName(_ name: String?) -> String { name ?? defaultName }

    static func root() -> URL {
        let library = (try? FileManager.default.url(
            for: .libraryDirectory, in: .userDomainMask, appropriateFor: nil, create: true
        )) ?? FileManager.default.temporaryDirectory
        return library.appendingPathComponent("Guests", isDirectory: true)
    }

    static func directory(_ name: String) -> URL {
        root().appendingPathComponent(name, isDirectory: true)
    }

    /// The profiles besides Default, in name order.
    static func names() -> [String] {
        let urls = (try? FileManager.default.contentsOfDirectory(
            at: root(), includingPropertiesForKeys: [.isDirectoryKey], options: [.skipsHiddenFiles]
        )) ?? []
        return urls
            .filter { (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true }
            .map(\.lastPathComponent)
            .filter(isValid)
            .sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    }

    /// The profile the next launch runs: nil for Default, and for a stored
    /// name whose folder is gone.
    static func selected(_ defaults: UserDefaults = .standard) -> String? {
        guard let name = defaults.string(forKey: selectedKey), isValid(name),
              FileManager.default.fileExists(atPath: directory(name).path)
        else { return nil }
        return name
    }

    static func select(_ name: String?, _ defaults: UserDefaults = .standard) {
        if let name {
            defaults.set(name, forKey: selectedKey)
        } else {
            defaults.removeObject(forKey: selectedKey)
        }
    }

    /// ASCII letters, digits, "-" and "_": the disk's path goes to Linux in a
    /// kernel argument, which takes no space.
    static func isValid(_ name: String) -> Bool {
        guard (1...maximumLength).contains(name.count),
              name.caseInsensitiveCompare(defaultName) != .orderedSame
        else { return false }
        return name.unicodeScalars.allSatisfy {
            ($0.isASCII && CharacterSet.alphanumerics.contains($0)) || $0 == "-" || $0 == "_"
        }
    }

    enum Problem: LocalizedError {
        case invalid
        case exists

        var errorDescription: String? {
            switch self {
            case .invalid:
                String(localized: "Use 1 to 24 letters, numbers, - or _, and a name other than Default.")
            case .exists:
                String(localized: "An Android with that name already exists.")
            }
        }
    }

    static func create(_ name: String) throws {
        guard isValid(name) else { throw Problem.invalid }
        guard !names().contains(where: { $0.caseInsensitiveCompare(name) == .orderedSame }) else {
            throw Problem.exists
        }
        try FileManager.default.createDirectory(at: directory(name), withIntermediateDirectories: true)
    }

    /// Deletes a profile that is not running, with everything it stored.
    static func delete(_ name: String) throws {
        guard isValid(name), name != running else { return }
        try FileManager.default.removeItem(at: directory(name))
        forgetKey?(name)
        if UserDefaults.standard.string(forKey: selectedKey) == name { select(nil) }
    }

    /// Stores the choice and closes Andarium, so the next launch runs it.
    static func switchAndClose(to name: String?) {
        select(name)
        // Leave to the Home Screen first, then end once the choice is written.
        UIControl().sendAction(#selector(URLSessionTask.suspend), to: UIApplication.shared, for: nil)
        Task {
            try? await Task.sleep(for: .milliseconds(700))
            exit(0)
        }
    }
}

// MARK: Section

/// "Androids" on Home and on the first-launch screen: which Android this
/// session runs, and a menu to switch to another, create one or delete one.
struct GuestProfilesSection: View {
    @Environment(AppModel.self) private var model

    @State private var names: [String] = []
    @State private var creating = false
    @State private var newName = ""
    @State private var failure: String?
    @State private var switchTarget: SwitchTarget?
    @State private var deleteTarget: String?

    /// nil names Default.
    struct SwitchTarget: Identifiable {
        let name: String?
        var id: String { name ?? "" }
    }

    private var running: String? { GuestProfiles.running }
    private var others: [String?] {
        ([nil] + names.map(Optional.some)).filter { $0 != running }
    }
    private var deletable: [String] { names.filter { $0 != running } }

    var body: some View {
        if GuestProfiles.switchable {
            HomeSection(title: "Androids") {
                OptionRow(
                    title: GuestProfiles.displayName(running), symbol: "square.stack.3d.up.fill",
                    detail: String(localized: "Running now")
                ) {
                    menu
                }
            } footer: {
                SectionNote(String(localized: "Each Android has its own apps, accounts and files. Switching closes Andarium: open it again to start the one you chose."))
            }
            .id("guest-profiles")
            .onAppear { names = GuestProfiles.names() }
            .alert("New Android", isPresented: $creating) {
                TextField("Name", text: $newName)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Create") { create() }
                Button("Cancel", role: .cancel) { newName = "" }
            } message: {
                Text("Letters, numbers, - and _, up to 24 characters.")
            }
            .alert(
                switchTarget.map { "Switch to \(GuestProfiles.displayName($0.name))?" } ?? "",
                isPresented: Binding(get: { switchTarget != nil }, set: { if !$0 { switchTarget = nil } }),
                presenting: switchTarget
            ) { target in
                Button("Close Andarium") { GuestProfiles.switchAndClose(to: target.name) }
                Button("Not Now", role: .cancel) {}
            } message: { target in
                Text("Andarium closes. Open it again to start \(GuestProfiles.displayName(target.name)). \(GuestProfiles.displayName(running)) keeps everything it stored.")
            }
            .alert(
                deleteTarget.map { "Delete \($0)?" } ?? "",
                isPresented: Binding(get: { deleteTarget != nil }, set: { if !$0 { deleteTarget = nil } }),
                presenting: deleteTarget
            ) { name in
                Button("Delete", role: .destructive) { delete(name) }
                Button("Cancel", role: .cancel) {}
            } message: { name in
                Text("Everything \(name) stored, its apps, accounts and files, is deleted. This cannot be undone.")
            }
            .alert(
                "The Android could not be changed",
                isPresented: Binding(get: { failure != nil }, set: { if !$0 { failure = nil } })
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(failure ?? "")
            }
        }
    }

    private var menu: some View {
        Menu {
            if !others.isEmpty {
                Section("Switch to") {
                    ForEach(others, id: \.self) { name in
                        Button(GuestProfiles.displayName(name)) { switchTarget = SwitchTarget(name: name) }
                    }
                }
            }
            Button("New Android…", systemImage: "plus") {
                newName = ""
                creating = true
            }
            if !deletable.isEmpty {
                Menu("Delete", systemImage: "trash") {
                    ForEach(deletable, id: \.self) { name in
                        Button(name, role: .destructive) { deleteTarget = name }
                    }
                }
            }
        } label: {
            Text("Switch")
                .font(.subheadline.weight(.semibold))
        }
        .buttonStyle(.bordered)
        .disabled(model.busy != nil)
        .accessibilityIdentifier("home-guest-profiles")
    }

    private func create() {
        let name = newName.trimmingCharacters(in: .whitespaces)
        newName = ""
        do {
            try GuestProfiles.create(name)
            names = GuestProfiles.names()
            // Offer the switch once the naming alert has gone.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { switchTarget = SwitchTarget(name: name) }
        } catch {
            failure = error.localizedDescription
        }
    }

    private func delete(_ name: String) {
        do {
            try GuestProfiles.delete(name)
        } catch {
            failure = error.localizedDescription
        }
        names = GuestProfiles.names()
    }
}
