// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import SwiftUI

/// "Profiles" on the first-launch screen, where there is no guest and
/// so no Virtual machine section for the row to be in. There is nothing to show
/// where the install has no switcher (a harness's launch, the previews).
struct VirtualMachinesSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let switcher = model.machines {
            HomeSection(title: "Profiles") {
                VirtualMachineRow(switcher: switcher)
            } footer: {
                VirtualMachineNotes(switcher: switcher)
            }
        }
    }
}

/// The virtual machine this session runs, the one the next start runs when it is
/// another, and a menu to choose, make or delete. On Home it follows Snapshots
/// in the Virtual machine section and is drawn as that section's rows are
/// (`inSystemSection`); on the first-launch screen it is the one row of
/// `VirtualMachinesSection`.
struct VirtualMachineRow: View {
    @Environment(AppModel.self) private var model
    let switcher: VirtualMachineSwitcher
    var inSystemSection = false

    var body: some View {
        Group {
            if inSystemSection {
                HStack(alignment: .headerCenter, spacing: 12) {
                    tile
                    lines.frame(maxWidth: .infinity, alignment: .leading)
                    menu
                }
                .padding(.vertical, 12)
            } else {
                HStack(spacing: 12) {
                    tile
                    lines
                    Spacer(minLength: 8)
                    menu
                }
                .padding(.vertical, 8)
            }
        }
        .padding(.horizontal, 16)
        .frame(minHeight: 54)
        // The panel the row sits in on the first-launch screen, which a test
        // measures the lines against.
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("home-virtual-machines-card")
        .id("virtual-machines")
        .onAppear { switcher.refresh() }
    }

    private var tile: some View { IconTile(symbol: "square.stack.3d.up.fill") }

    /// The name and "In use", which the section's rows centre their tile and
    /// button on, and the next start's line beneath them.
    private var lines: some View {
        VStack(alignment: .leading, spacing: 1) {
            VStack(alignment: .leading, spacing: 1) {
                Text(switcher.inUseName)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("home-virtual-machine-name")
                Text(VirtualMachineWords.inUse)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("home-virtual-machine-state")
            }
            .alignmentGuide(.headerCenter) { $0[VerticalAlignment.center] }
            if switcher.isChangePending {
                Text(VirtualMachineWords.nextStart(switcher.nextName))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("home-virtual-machine-next")
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(switcher.spoken)
        .accessibilityIdentifier("home-virtual-machine-in-use")
    }

    private var menu: some View {
        let enabled = model.busy == nil && !switcher.isDeleting && switcher.isReadable
        return Group {
            if inSystemSection {
                Menu {
                    menuItems
                } label: {
                    SystemCapsule(title: String(localized: "Switch"), isEnabled: enabled)
                }
                .buttonStyle(.plain)
            } else {
                Menu {
                    menuItems
                } label: {
                    Text("Switch")
                        .font(.subheadline.weight(.semibold))
                }
                .buttonStyle(.bordered)
            }
        }
        .disabled(!enabled)
        .accessibilityLabel(String(localized: "Choose profile"))
        // Voice Control matches what is drawn: "Tap Switch" finds it, as its name does.
        .accessibilityInputLabels([String(localized: "Switch"), String(localized: "Choose profile")])
        .accessibilityIdentifier("home-virtual-machines")
    }

    @ViewBuilder
    private var menuItems: some View {
        Section(String(localized: "Next start", comment: "The heading of the virtual machines to choose from: the one the next start runs.")) {
            ForEach(switcher.options) { option in
                Button {
                    switcher.choose(option.id)
                } label: {
                    if option.isChosen {
                        Label(option.name, systemImage: "checkmark")
                    } else {
                        Text(option.name)
                    }
                }
            }
        }
        Button("Profiles", systemImage: "square.stack.3d.up") { model.sheet = .profiles }
        Button("New virtual machine…", systemImage: "plus") { switcher.beginCreate() }
        if !switcher.machines.isEmpty {
            Menu("Delete…", systemImage: "trash") {
                ForEach(switcher.machines) { machine in
                    let block = switcher.deleteBlock(machine)
                    Button(role: .destructive) {
                        switcher.requestDelete(machine)
                    } label: {
                        Text(machine.name)
                        if let block { Text(block) }
                    }
                    .disabled(block != nil)
                }
            }
        }
    }
}

/// What is said beneath the section that holds the row.
struct VirtualMachineNotes: View {
    let switcher: VirtualMachineSwitcher

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if !switcher.isReadable {
                SectionNote(VirtualMachineWords.unreadable)
            } else if switcher.isChangePending {
                SectionNote(VirtualMachineWords.reopen(to: switcher.nextName).keepingTogether)
            }
            SectionNote(String(localized: "Each profile has its own apps, accounts and files."))
        }
    }
}

/// The dialogs of choosing, making and deleting. They are attached at the root
/// of Home, above the choice of layout: Home lays itself out again while the
/// keyboard is up, which recreates the row and would take a dialog of its own
/// away. The Profiles sheet has its own, which presents them while it is up.
struct VirtualMachineAlerts: ViewModifier {
    @Environment(AppModel.self) private var model
    var inSheet = false

    /// Only one of the two presents at a time.
    private var presents: Bool { inSheet == (model.sheet == .profiles) }

    private func bind<Value>(_ keyPath: ReferenceWritableKeyPath<VirtualMachineSwitcher, Value>, _ fallback: Value) -> Binding<Value> {
        Binding(
            get: { presents ? model.machines?[keyPath: keyPath] ?? fallback : fallback },
            set: { if presents { model.machines?[keyPath: keyPath] = $0 } })
    }

    /// A dialog that is up while `value` is set, and clears it when it goes.
    private func present<Value>(_ keyPath: ReferenceWritableKeyPath<VirtualMachineSwitcher, Value?>) -> Binding<Bool> {
        Binding(
            get: { presents && model.machines?[keyPath: keyPath] != nil },
            set: { if !$0 && presents { model.machines?[keyPath: keyPath] = nil } })
    }

    func body(content: Content) -> some View {
        let switcher = model.machines
        content
            .alert("New profile", isPresented: bind(\.creating, false)) {
                TextField("Name", text: bind(\.draft, ""))
                    .autocorrectionDisabled()
                Button("Create") { switcher?.create() }
                    .disabled(!(switcher?.canCreate ?? false))
                Button("Cancel", role: .cancel) { switcher?.cancelCreate() }
            } message: {
                Text(VirtualMachineWords.tooLong)
            }
            .alert(
                String(localized: "Close and reopen Andarium"),
                isPresented: present(\.choiceAlert),
                presenting: switcher?.choiceAlert
            ) { _ in
                Button("OK", role: .cancel) {}
            } message: { choice in
                Text(VirtualMachineWords.alertMessage(next: choice.next, inUse: choice.inUse).keepingTogether)
            }
            .alert(
                switcher?.pendingDelete.map { String(localized: "Delete “\($0.name)”?") } ?? "",
                isPresented: present(\.pendingDelete)
            ) {
                Button("Delete", role: .destructive) { switcher?.confirmDelete() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text(String(localized: "All its data and its snapshots are deleted. This can’t be undone.").keepingTogether)
            }
            .alert(
                switcher?.failure?.title ?? "",
                isPresented: present(\.failure)
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                if let message = switcher?.failure?.message, !message.isEmpty { Text(message) }
            }
    }
}

extension View {
    /// The dialogs of Home's virtual machine row.
    func virtualMachineAlerts() -> some View { modifier(VirtualMachineAlerts()) }
}
