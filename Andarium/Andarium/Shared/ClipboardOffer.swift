// SPDX-License-Identifier: GPL-2.0-or-later

import AndariumCore
import Foundation
import SwiftUI

/// The card over the session that offers to send a copy made on this device to Android: it holds the system's Paste
/// control, whose tap reads the pasteboard with no prompt. The run's clipboard says when there is something to
/// offer (`ClipboardSync.checkOffer`), from the pasteboard's change count and whether it holds text, never its
/// text. The card goes by itself after `lingerFor` (never while VoiceOver runs), with its close button, on a tap, on
/// the next copy (which brings a card of its own), and with the run or the application leaving the front.
struct ClipboardOffer: Equatable, Identifiable {
    /// The offer's number. Each offer draws a fresh control: iOS refuses a control that was made before the
    /// application came to the front, and the control of an offer that was replaced must not live on.
    let id: Int

    /// How long an offer stays when nothing touches it.
    static let lingerFor = Duration.seconds(8)
}

extension AppModel {
    /// A copy on this device is there to be sent: a card with a fresh control, told once, with its time.
    func offerClipboardPaste() {
        clipboardOfferNumber += 1
        clipboardOffer = ClipboardOffer(id: clipboardOfferNumber)
        announce(ClipboardWords.offerAnnouncement)
        clipboardOfferExpiry?.cancel()
        clipboardOfferExpiry = nil
        // A person who has VoiceOver on is not hurried: the card stays until a tap, a close or the next copy.
        guard !voiceOverRunning() else { return }
        clipboardOfferExpiry = Task { [weak self] in
            await self?.clipboardNoticeSleep(ClipboardOffer.lingerFor)
            guard !Task.isCancelled else { return }
            self?.endClipboardOffer()
        }
    }

    /// The offer is over, however it ended: nothing shows.
    func endClipboardOffer() {
        clipboardOfferExpiry?.cancel()
        clipboardOfferExpiry = nil
        guard clipboardOffer != nil else { return }
        clipboardOffer = nil
    }
}

/// The card: a caption and a close button over the system's Paste control. It must stay opaque and still: iOS
/// refuses a Paste control that is faded, covered, scaled down or moving (the tap then asks the person for
/// permission), so nothing here, and nothing in the notice column around it, sets an opacity, a blur or a scale on
/// the card or animates it.
struct ClipboardOfferBanner: View {
    let paste: any ClipboardPasting
    let close: () -> Void

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            HStack(spacing: 12) {
                Image(systemName: "doc.on.doc")
                    .font(.title3)
                    .foregroundStyle(Color.accentColor)
                    .frame(width: 28)
                    .accessibilityHidden(true)
                Text(ClipboardWords.offerCaption)
                    .noticeTitleText()
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button(action: close) {
                    Image(systemName: "xmark")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(.secondary)
                        // A 44-point target, drawn as the 28-point mark.
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .padding(-8)
                .accessibilityLabel(AndroidAppsWords.dismiss)
                .accessibilityIdentifier("clipboard-offer-close")
            }
            ClipboardPasteControl(paste: paste, hint: ClipboardWords.offerHint)
                .fixedSize()
                .accessibilityIdentifier("clipboard-offer-paste")
        }
        .padding(.vertical, 10)
        .padding(.horizontal, 14)
        .frame(maxWidth: 480)
        .noticeBacking()
        .padding(.horizontal, 24)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("clipboard-offer")
    }
}
