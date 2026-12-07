// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import java.util.Arrays;
import java.util.Comparator;
import java.util.List;

/** Plain wire text and the UTF-16 boundaries it came from in the Android request. */
final class SpeechText {
    enum Style { VERBATIM, DIGITS, TELEPHONE }
    record Span(int start, int end, Style style) {}

    record Prepared(String text, int[] sourceBoundaries) {
        int sourceOffset(int offset) {
            return sourceBoundaries[offset];
        }
    }

    private SpeechText() {}

    static boolean canRouteToHost(CharSequence text) {
        return !text.isEmpty() && !SpeechChunks.isMarkup(text);
    }

    static Prepared prepare(String original, List<Span> spans) {
        var output = new StringBuilder(original.length());
        int[] boundaries = new int[2 * original.length() + 1];
        int cursor = 0;
        for (Span span : spans.stream().sorted(Comparator.comparingInt(Span::start)).toList()) {
            if (span.start() < cursor || span.end() <= span.start() || span.end() > original.length()
                    || splitsCodePoint(original, span.start()) || splitsCodePoint(original, span.end())) {
                continue;
            }
            copy(output, boundaries, original, cursor, span.start());
            if (span.style() == Style.TELEPHONE) {
                telephone(output, boundaries, original, span.start(), span.end());
            } else {
                for (int index = span.start(); index < span.end();) {
                    if (index > span.start()) {
                        output.append(' ');
                        boundaries[output.length()] = index;
                    }
                    int end = index + Character.charCount(original.codePointAt(index));
                    copy(output, boundaries, original, index, end);
                    index = end;
                }
            }
            cursor = span.end();
        }
        copy(output, boundaries, original, cursor, original.length());
        return new Prepared(output.toString(), Arrays.copyOf(boundaries, output.length() + 1));
    }

    private static void telephone(StringBuilder output, int[] boundaries, String text, int start, int end) {
        boolean wroteDigit = false;
        boolean separator = false;
        for (int index = start; index < end;) {
            int point = text.codePointAt(index);
            int next = index + Character.charCount(point);
            if (Character.isDigit(point)) {
                if (separator) {
                    output.append(' ');
                    boundaries[output.length()] = index;
                }
                copy(output, boundaries, text, index, next);
                wroteDigit = true;
                separator = false;
            } else if (wroteDigit) {
                separator = true;
            }
            index = next;
        }
        if (!wroteDigit) {
            copy(output, boundaries, text, start, end);
        }
    }

    private static void copy(StringBuilder output, int[] boundaries, String text, int start, int end) {
        if (start == end) {
            return;
        }
        boundaries[output.length()] = start;
        for (int index = start; index < end; index++) {
            output.append(text.charAt(index));
            boundaries[output.length()] = index + 1;
        }
    }

    private static boolean splitsCodePoint(String text, int index) {
        return index > 0 && index < text.length() && Character.isHighSurrogate(text.charAt(index - 1))
                && Character.isLowSurrogate(text.charAt(index));
    }
}
