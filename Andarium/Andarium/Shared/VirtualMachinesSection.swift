// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import SwiftUI

/// "Virtual machines" on Home and on the first-launch screen: the one this
/// session runs, the one the next start runs when it is another, and a menu to
/// choose, make or delete. There is nothing to show where the install has no
/// switcher (a harness's launch, the previews).
struct VirtualMachinesSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let switcher = model.machines {
            HomeSection(title: "Virtual machines") {
                row(switcher)
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    if !switcher.isReadable {
                        SectionNote(VirtualMachineWords.unreadable)
                    } else if switcher.isChangePending {
                        SectionNote(VirtualMachineWords.reopen(to: switcher.nextName).keepingTogether)
                    }
                    SectionNote(String(localized: "Each virtual machine has its own apps, accounts and files."))
                }
            }
            .id("virtual-machines")
            .onAppear { switcher.refresh() }
        }
    }

    private func row(_ switcher: VirtualMachineSwitcher) -> some View {
        HStack(spacing: 12) {
            IconTile(symbol: "square.stack.3d.up.fill")
            VStack(alignment: .leading, spacing: 1) {
                Text(switcher.inUseName)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("home-virtual-machine-name")
                Text(VirtualMachineWords.inUse)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("home-virtual-machine-state")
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
            Spacer(minLength: 8)
            menu(switcher)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .frame(minHeight: 54)
        // The panel the row sits in, which a test measures the lines against.
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("home-virtual-machines-card")
    }

    private func menu(_ switcher: VirtualMachineSwitcher) -> some View {
        Menu {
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
        } label: {
            Text("Switch")
                .font(.subheadline.weight(.semibold))
        }
        .buttonStyle(.bordered)
        .disabled(model.busy != nil || switcher.isDeleting || !switcher.isReadable)
        .accessibilityLabel(String(localized: "Choose virtual machine"))
        // Voice Control matches what is drawn: "Tap Switch" finds it, as its name does.
        .accessibilityInputLabels([String(localized: "Switch"), String(localized: "Choose virtual machine")])
        .accessibilityIdentifier("home-virtual-machines")
    }
}

/// The dialogs of the section. They are attached once, at the root of Home,
/// above the choice of layout: Home lays itself out again while the keyboard
/// is up, which recreates the section and would take a dialog of its own away.
struct VirtualMachineAlerts: ViewModifier {
    @Environment(AppModel.self) private var model

    private func bind<Value>(_ keyPath: ReferenceWritableKeyPath<VirtualMachineSwitcher, Value>, _ fallback: Value) -> Binding<Value> {
        Binding(
            get: { model.machines?[keyPath: keyPath] ?? fallback },
            set: { model.machines?[keyPath: keyPath] = $0 })
    }

    func body(content: Content) -> some View {
        let switcher = model.machines
        content
            .alert("New virtual machine", isPresented: bind(\.creating, false)) {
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
                isPresented: Binding(
                    get: { model.machines?.choiceAlert != nil },
                    set: { if !$0 { model.machines?.choiceAlert = nil } }),
                presenting: switcher?.choiceAlert
            ) { _ in
                Button("OK", role: .cancel) {}
            } message: { choice in
                Text(VirtualMachineWords.alertMessage(next: choice.next, inUse: choice.inUse).keepingTogether)
            }
            .alert(
                switcher?.pendingDelete.map { String(localized: "Delete “\($0.name)”?") } ?? "",
                isPresented: Binding(
                    get: { model.machines?.pendingDelete != nil },
                    set: { if !$0 { model.machines?.pendingDelete = nil } })
            ) {
                Button("Delete", role: .destructive) { switcher?.confirmDelete() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text(String(localized: "All its data and its snapshots are deleted. This can’t be undone.").keepingTogether)
            }
            .alert(
                switcher?.failure?.title ?? "",
                isPresented: Binding(
                    get: { model.machines?.failure != nil },
                    set: { if !$0 { model.machines?.failure = nil } })
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                if let message = switcher?.failure?.message, !message.isEmpty { Text(message) }
            }
    }
}

extension View {
    /// The dialogs of Home's Virtual machines section.
    func virtualMachineAlerts() -> some View { modifier(VirtualMachineAlerts()) }
}
