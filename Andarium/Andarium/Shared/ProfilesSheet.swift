// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import SwiftUI

/// Every profile as a small tree, the one in use first: its root is the
/// profile as it is now, and its snapshots hang below it, newest first. A
/// snapshot's page and the page about space are pushed on every size. The
/// sheet opens only from Home, which exists only while the guest is stopped.
struct ProfilesSheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        if let switcher = model.machines {
            sheet(switcher)
        }
    }

    private func sheet(_ switcher: VirtualMachineSwitcher) -> some View {
        @Bindable var store = model.snapshots
        return NavigationStack(path: $store.route) {
            List {
                if !switcher.isReadable {
                    Section {
                        Text(VirtualMachineWords.unreadable).foregroundStyle(.secondary)
                    }
                }
                ForEach(model.profiles.trees) { tree in
                    ProfileTreeSection(tree: tree)
                }
                if let deleting = switcher.deleting {
                    Section {
                        ProfileDeletingRow(name: deleting.name)
                    }
                }
                Section {
                } footer: {
                    VStack(alignment: .leading, spacing: 4) {
                        if switcher.isReadable, switcher.isChangePending {
                            Text(VirtualMachineWords.reopen(to: switcher.nextName).keepingTogether)
                        }
                        Text(ProfileWords.eachHasItsOwn)
                    }
                }
            }
            .listSectionSpacing(14)
            .navigationTitle(ProfileWords.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    if store.isWorking {
                        ProgressView().accessibilityLabel("Working")
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .accessibilityIdentifier("profiles-done")
                }
            }
            .navigationDestination(for: SnapshotPage.self) { page in
                switch page {
                case .snapshot(let id): SnapshotDetail(id: id, pushed: true).id(id)
                case .space: SnapshotSpacePage(pushed: true)
                }
            }
        }
        .modifier(SnapshotPrompts())
        .presentationSizing(.form)
        .task {
            await store.reload()
            store.raiseTakeIfAsked()
        }
        // Read again when the list of profiles changes.
        .task(id: switcher.machines) { await model.profiles.load() }
        // The sheet opens at its folded list again next time.
        .onDisappear {
            Task { await store.flushName() }
            store.route = []
            store.problem = nil
            store.takeWhenReady = false
            model.profiles.closed()
        }
    }
}

/// One profile: the root, its snapshots, "Show all" where the tree is folded,
/// and what its footer says.
struct ProfileTreeSection: View {
    @Environment(AppModel.self) private var model
    let tree: ProfileTree

    var body: some View {
        let all = tree.snapshots ?? []
        let count = ProfileTree.shown(
            of: all.count, inUse: tree.isInUse, unfolded: model.profiles.unfolded.contains(tree.id))
        let shown = Array(all.prefix(count))
        let folded = count < all.count
        Section {
            root(hasChildren: !shown.isEmpty)
            if !tree.isInUse, tree.snapshots?.isEmpty == true {
                Text(ProfileWords.noSnapshots)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .treeRow(RailSpec(dot: .none), leading: 30)
            }
            ForEach(shown) { item in
                snapshot(item, last: !folded && item.id == shown.last?.id)
            }
            if folded {
                showAll(all.count)
            }
        } footer: {
            if tree.isInUse {
                Button(SnapshotWords.spaceLink) { model.snapshots.route.append(.space) }
                    .font(.footnote)
                    .accessibilityIdentifier("profiles-space")
            } else if tree.snapshots?.isEmpty == false {
                Text(ProfileWords.otherSnapshots(of: tree.name))
            }
        }
    }

    private func root(hasChildren: Bool) -> some View {
        let total = model.snapshots.total
        let line = tree.line(total: total)
        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(tree.name)
                    .font(.headline)
                    .lineLimit(2)
                    .truncationMode(.middle)
                // Keeps its height while the snapshots are read.
                Text(line.isEmpty ? "\u{00A0}" : line)
                    .font(.footnote)
                    .foregroundStyle(tree.standing == .chosen ? Color.accentColor : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
        }
        .treeRow(.root(inUse: tree.isInUse, hasChildren: hasChildren), leading: 30)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(tree.spoken(total: total))
        .accessibilityAddTraits(.isHeader)
        .accessibilityIdentifier("profiles-root")
    }

    @ViewBuilder
    private func snapshot(_ item: SnapshotSummary, last: Bool) -> some View {
        let store = model.snapshots
        if tree.isInUse {
            let fresh = store.fresh == item.id
            Button {
                store.route.append(.snapshot(item.id))
            } label: {
                SnapshotRow(item: item, frees: store.frees(item))
                    .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .modifier(SnapshotRowActions(item: item))
            .treeRow(.child(fresh ? .fresh : .snapshot, last: last), leading: 34, highlighted: fresh)
            .animation(.default, value: store.fresh)
            .accessibilityIdentifier("profiles-snapshot")
        } else {
            SnapshotRow(item: item, frees: nil, showsSize: false)
                .opacity(0.75)
                .treeRow(.child(.snapshot, last: last), leading: 34)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("profiles-snapshot")
        }
    }

    private func showAll(_ count: Int) -> some View {
        Button {
            model.profiles.unfold(tree.id)
        } label: {
            Text(ProfileWords.showAll(count))
                .font(.subheadline)
                .foregroundStyle(Color.accentColor)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .treeRow(.child(.none, last: true), leading: 34)
        .accessibilityIdentifier("profiles-show-all")
    }
}

/// A profile whose delete is under way: its name, and that it is going.
struct ProfileDeletingRow: View {
    let name: String

    var body: some View {
        HStack {
            Text(name).foregroundStyle(.secondary)
            Spacer(minLength: 8)
            ProgressView().controlSize(.small)
        }
        .treeRow(RailSpec(dot: .leaving), leading: 30)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel([name, ProfileWords.deleting].joined(separator: VirtualMachineWords.joint()))
        .accessibilityIdentifier("profiles-deleting")
    }
}
