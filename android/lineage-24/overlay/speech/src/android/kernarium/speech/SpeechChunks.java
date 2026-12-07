// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import java.text.BreakIterator;
import java.util.Locale;

final class SpeechChunks {
    static final long BYTE_LIMIT = 4L * 1024 * 1024;
    static final int BUFFER_SIZE = 8192;

    private final CharSequence text;
    private final BreakIterator sentences;
    private final int limit;
    private int offset;

    SpeechChunks(CharSequence text, Locale locale, int rate) {
        this.text = text;
        limit = Math.max(30, 3 * Math.min(100, rate));
        sentences = BreakIterator.getSentenceInstance(locale);
        sentences.setText(text.toString());
    }

    boolean hasNext() {
        return offset < text.length();
    }

    CharSequence next() {
        int end = Math.min(offset + limit, text.length());
        if (end < text.length()) {
            int sentence = sentences.preceding(end + 1);
            if (sentence >= offset + 30) {
                end = sentence;
            } else {
                int word = -1;
                for (int i = end; i >= offset + 30; --i) {
                    char previous = text.charAt(i - 1);
                    if (Character.isWhitespace(previous)) {
                        if (word < 0) {
                            word = i;
                        }
                    } else if (",;:،؛、，；：".indexOf(previous) >= 0) {
                        word = i;
                        break;
                    }
                }
                if (word >= 0) {
                    end = word;
                }
            }
            // A UTF-16 boundary has to leave a whole supplementary character on one side.
            if (Character.isHighSurrogate(text.charAt(end - 1))
                    && Character.isLowSurrogate(text.charAt(end))) {
                --end;
            }
        }
        CharSequence chunk = text.subSequence(offset, end);
        offset = end;
        return chunk;
    }

    static long deadlineMillis(int characters, int rate) {
        long denominator = 14L * rate;
        return Math.max(2000, (300_000L * characters + denominator - 1) / denominator);
    }
}
