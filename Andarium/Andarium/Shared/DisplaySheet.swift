// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import SwiftUI
import UIKit

/// What Home's Display row and its sheet say of their own. The sheet's two
/// parts keep their words (`ScreenAreaWords`, `ResolutionWords`).
enum DisplayWords {
    static let title = String(localized: "Display")
    static let change = String(localized: "Change")
    static let changeAccessibility = String(localized: "Change display settings")
    static let footer = String(localized: "Takes effect at the next start.")

    /// The row's line under its title: "804 × 1748 · Whole screen", the screen
    /// area only where the device offers the choice. Neither known: a blank
    /// that holds the line's height. A narrow line breaks after the dot, never
    /// inside the area's name.
    static func summary(layout: GuestDisplayLayout?, area: ScreenArea?) -> String {
        let name = area.map { ScreenAreaWords.name(of: $0).replacingOccurrences(of: " ", with: "\u{00A0}") }
        let parts = [layout.map { ResolutionWords.pixels($0) }, name].compactMap { $0 }
        return parts.isEmpty ? "\u{00A0}" : ResolutionWords.joined(parts)
    }

    /// What VoiceOver reads for the row.
    static func spokenSummary(layout: GuestDisplayLayout?, area: ScreenArea?) -> String {
        let parts = [layout.map { ResolutionWords.spokenPixels($0) }, area.map { ScreenAreaWords.name(of: $0) }]
        return ([title] + parts.compactMap { $0 }).joined(separator: ", ")
    }
}

/// The guest's display, as a row of Virtual machine in the shape of its others:
/// the pixels the guest will get and, where the device offers the choice
/// (`AppModel.offersScreenArea`), how much of the screen it takes, with Change
/// opening the sheet that changes both (`DisplaySheet`). Where neither has
/// anything to choose, the capsule dims.
struct DisplayRow: View {
    static let symbol = "rectangle.inset.filled"

    @Environment(AppModel.self) private var model

    var body: some View {
        let layout = model.resolutionLayout
        let area = model.offersScreenArea ? model.screenAreaTicked : nil
        SystemRow(
            symbol: Self.symbol, title: DisplayWords.title,
            subtitle: DisplayWords.summary(layout: layout, area: area),
            spoken: DisplayWords.spokenSummary(layout: layout, area: area),
            button: SystemRowButton(
                title: DisplayWords.change, identifier: "home-display-change",
                accessibilityName: DisplayWords.changeAccessibility,
                inputLabels: [DisplayWords.change, DisplayWords.changeAccessibility],
                isEnabled: model.resolutionChoices.hasChoice || model.offersScreenArea,
                action: { model.sheet = .display }
            )
        )
        .id("display")
    }
}

/// The Display sheet as Home presents it. It places itself on a folding
/// display. While VoiceOver runs it has the full height alone, as Settings
/// over a session has.
struct PresentedDisplaySheet: View {
    let model: AppModel
    /// Read when the sheet comes up and whenever VoiceOver turns on or off
    /// while it is up.
    @State private var voiceOver: Bool

    init(model: AppModel) {
        self.model = model
        _voiceOver = State(initialValue: model.voiceOverRunning())
    }

    var body: some View {
        DisplaySheet(voiceOver: voiceOver)
            .environment(model)
            .foldSheet(model, fullHeight: voiceOver)
            .onReceive(NotificationCenter.default.publisher(
                for: UIAccessibility.voiceOverStatusDidChangeNotification)) { _ in
                voiceOver = model.voiceOverRunning()
            }
            // A change between reading it in `init` and listening above is not heard.
            .onAppear { voiceOver = model.voiceOverRunning() }
    }
}

/// Change on the Display row: the screen area's choices for the display, each
/// with a picture of where Android goes and a line, then every resolution, the
/// sharpest first, with its pixels for the area ticked and its density. One
/// Save keeps what was changed and nothing else; both take effect when the
/// guest next starts.
struct DisplaySheet: View {
    let voiceOver: Bool

    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    /// The screen area picked; nil until a row is.
    @State private var area: ScreenArea?
    /// The tick the display showed when the first screen area was picked. A pick is a change from it, whatever
    /// display the sheet is on by then (a phone that unfolds while the sheet is open ticks another row for the same
    /// stored value, and a pick made before is still a pick).
    @State private var baseline: ScreenArea?
    /// The resolution picked; nil until a row is. A scale and not a row, as the screen's choices can change under
    /// the sheet (a phone that unfolds).
    @State private var resolution: GuestDisplayScale?
    @State private var detent = PresentationDetent.large
    /// VoiceOver has run with the sheet up.
    @State private var voiceOverRan = false

    /// The screen area ticked in the sheet; nil where the device offers no choice of it. A pick that the display
    /// in use does not list (Extend to bottom, picked on a display with a housing, and the phone unfolds) is shown
    /// as the row that stands for it there.
    private var shownArea: ScreenArea? {
        guard model.offersScreenArea, let display = model.screenAreaDisplay, let current = model.screenAreaTicked
        else { return nil }
        return area.map { $0.ticked(on: display, releaseHasHelper: model.displayEdges >= 1) } ?? current
    }

    /// The resolution ticked in the sheet, an index of the screen's choices.
    private var shownResolution: Int {
        resolution.map { model.resolutionChoices.index(nearest: $0) } ?? model.resolutionIndex
    }

    private var areaChanged: Bool { area != nil && area != baseline }
    private var resolutionChanged: Bool { shownResolution != model.resolutionIndex }

    var body: some View {
        let isPad = UIDevice.current.userInterfaceIdiom == .pad
        let areas = model.offersScreenArea ? model.screenAreaDisplay.map(ScreenArea.choices(on:)) ?? [] : []
        // An iPad's sheet keeps the whole screen once VoiceOver ran with it up, as a phone's stays at full height.
        let page = voiceOver || (isPad && voiceOverRan)
        let height = Self.height(areas: areas.count, resolutions: model.resolutionChoices.count)
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    if let display = model.screenAreaDisplay, let shown = shownArea {
                        heading(ScreenAreaWords.title)
                        group { areaRows(areas, on: display, shown: shown) }
                            .padding(.bottom, 14)
                    }
                    heading(ResolutionWords.title)
                    group { resolutionRows() }
                    Text(DisplayWords.footer)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 16)
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 24)
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle(DisplayWords.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", role: .cancel) { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        save()
                        dismiss()
                    }
                    .fontWeight(.semibold)
                    .disabled(!areaChanged && !resolutionChanged)
                    .accessibilityIdentifier("display-save")
                }
            }
        }
        // A form sheet of its own height on an iPad. The system applies a new sizing to a sheet that is up only
        // when its detents change too.
        .presentationDetents(page ? [.large] : isPad ? [.height(height)] : [.medium, .large], selection: $detent)
        .presentationSizing(DisplaySheetSizing(page: page, height: height))
        // A stray swipe down loses nothing: Cancel is what drops the picks.
        .interactiveDismissDisabled(areaChanged || resolutionChanged)
        // VoiceOver runs as the sheet opens or turns on with it up. A phone's sheet stays at the full height when
        // VoiceOver turns off again, until it is dragged down.
        .onChange(of: voiceOver, initial: true) { _, on in
            if on {
                detent = .large
                voiceOverRan = true
            }
        }
    }

    private func save() {
        // Read before either is kept: keeping one changes what is shown.
        let choices = model.resolutionChoices
        let picked = resolutionChanged ? choices.scale(at: shownResolution) : nil
        if let area, let baseline, let stored = ScreenArea.stored(picked: area, opened: baseline) {
            model.setScreenArea(stored)
        }
        if let picked { model.chooseResolution(picked) }
    }

    /// The bar and the margins are 72 points, a heading 30, a screen area's row 84 and a resolution's 61, and the
    /// footer with the bottom margin 50.
    private static func height(areas: Int, resolutions: Int) -> CGFloat {
        let areaPart: CGFloat = areas > 0 ? 30 + CGFloat(areas) * 84 + 14 + 8 : 0
        return min(72 + areaPart + 30 + CGFloat(resolutions) * 61 + 50, 820)
    }

    private func heading(_ text: String) -> some View {
        Text(text)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(.secondary)
            .padding(.leading, 16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityAddTraits(.isHeader)
    }

    private func group(@ViewBuilder _ content: () -> some View) -> some View {
        VStack(spacing: 0, content: content)
            .background(Color(uiColor: .secondarySystemGroupedBackground), in: .rect(cornerRadius: 26))
    }

    // MARK: The screen area

    private func areaRows(_ choices: [ScreenArea], on display: ScreenAreaDisplay, shown: ScreenArea) -> some View {
        let helper = model.displayEdges >= 1
        return ForEach(choices, id: \.self) { choice in
            if choice != choices.first { Divider().padding(.leading, 76) }
            let available = ScreenArea.isAvailable(choice, on: display, releaseHasHelper: helper)
            Button {
                // The row that is ticked for the display now shown is where the person already is.
                guard choice != shown else { return }
                if baseline == nil { baseline = model.screenAreaTicked }
                area = choice
            } label: {
                areaRow(choice, on: display, available: available, selected: choice == shown)
            }
            .modifier(AreaRowButtonStyle(available: available))
            .disabled(!available)
            .accessibilityLabel(
                "\(ScreenAreaWords.name(of: choice)), "
                    + (available ? ScreenAreaWords.line(of: choice, on: display) : ScreenAreaWords.unavailable))
            // Voice Control matches what is drawn: "Tap Safe area" finds the row.
            .accessibilityInputLabels([ScreenAreaWords.name(of: choice)])
            .accessibilityAddTraits(choice == shown ? .isSelected : [])
            .accessibilityIdentifier("screen-area-choice-\(choice.rawValue)")
        }
    }

    private func areaRow(_ choice: ScreenArea, on display: ScreenAreaDisplay, available: Bool, selected: Bool) -> some View {
        // A row that cannot be picked has its picture and name dimmed, and not the line that says why.
        let dimmed = available ? 1.0 : 0.25
        return HStack(spacing: 16) {
            ScreenAreaDiagram(device: ScreenAreaDiagram.Device(model: model), area: choice)
                .opacity(dimmed)
            VStack(alignment: .leading, spacing: 2) {
                Text(ScreenAreaWords.name(of: choice)).foregroundStyle(.primary).opacity(dimmed)
                Text(available ? ScreenAreaWords.line(of: choice, on: display) : ScreenAreaWords.unavailable)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            Image(systemName: "checkmark")
                .fontWeight(.semibold)
                .foregroundStyle(Color.accentColor)
                .opacity(selected ? 1 : 0)
                .accessibilityHidden(true)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .contentShape(.rect)
    }

    // MARK: The resolution

    private func resolutionRows() -> some View {
        let choices = model.resolutionChoices
        let chosen = shownResolution
        let points = shownArea.map { model.displayPoints(for: $0) } ?? model.displayPoints
        let order = Array((0..<choices.count).reversed())
        // A row takes everything from `choices`: the screen's list can shrink while a row of the old one is drawn.
        return ForEach(order, id: \.self) { index in
            if index != order.first { Divider().padding(.leading, 54) }
            let layout = model.resolutionLayout(of: choices.scale(at: index), points: points)
            let dotsPerInch = GuestDisplayLayout.dotsPerInch(
                factor: choices.scale(at: index).resolved(nativeScale: choices.nativeScale) ?? 1)
            Button { resolution = choices.scale(at: index) } label: {
                resolutionRow(layout: layout, dotsPerInch: dotsPerInch, end: choices.end(at: index), selected: index == chosen)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(
                ResolutionWords.spokenChoice(layout: layout, dotsPerInch: dotsPerInch, end: choices.end(at: index)))
            .accessibilityAddTraits(index == chosen ? .isSelected : [])
            .accessibilityIdentifier("resolution-choice-\(index)")
        }
    }

    private func resolutionRow(
        layout: GuestDisplayLayout?, dotsPerInch: Int, end: ResolutionChoices.End?, selected: Bool
    ) -> some View {
        HStack(spacing: 12) {
            Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                .font(.title3)
                .foregroundStyle(selected ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(.tertiary))
                .frame(width: 26)
            VStack(alignment: .leading, spacing: 1) {
                Text(layout.map { ResolutionWords.pixels($0) } ?? "\u{2014}")
                    .monospacedDigit()
                Text(ResolutionWords.caption(dotsPerInch: dotsPerInch, end: end))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .frame(minHeight: 60)
        .contentShape(.rect)
    }
}

/// The plain style for a screen area that can be picked. The plain style dims
/// the whole of a disabled button, so a row that cannot be picked has a style
/// that draws it as it is, and dims its own parts.
private struct AreaRowButtonStyle: ViewModifier {
    let available: Bool

    func body(content: Content) -> some View {
        if available {
            content.buttonStyle(.plain)
        } else {
            content.buttonStyle(AsDrawn())
        }
    }

    private struct AsDrawn: ButtonStyle {
        func makeBody(configuration: Configuration) -> some View { configuration.label }
    }
}

/// A form-width sheet of a set size on an iPad, and a page while VoiceOver
/// runs, where the sheet has the full height. On iPhone the detents decide.
nonisolated private struct DisplaySheetSizing: PresentationSizing {
    let page: Bool
    let height: CGFloat

    func proposedSize(for root: PresentationSizingRoot, context: PresentationSizingContext) -> ProposedViewSize {
        page
            ? PagePresentationSizing.page.proposedSize(for: root, context: context)
            : FixedSheetSizing(width: 540, height: height).proposedSize(for: root, context: context)
    }
}
