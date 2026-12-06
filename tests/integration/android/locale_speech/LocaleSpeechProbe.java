/* SPDX-License-Identifier: Apache-2.0 */

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.content.res.Resources;
import android.graphics.Rect;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Spanned;
import android.text.style.LocaleSpan;
import android.view.accessibility.AccessibilityNodeInfo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeoutException;
import java.util.stream.Collectors;

/** Runs from app_process as the shell on a fresh proof guest. */
public final class LocaleSpeechProbe {
    private static final String WIZARD = "org.lineageos.setupwizard";
    private static final String TITLE_ID = WIZARD + ":id/sud_items_title";
    private static final int MAX_PAGES = 160;
    private static final long CHANGE_MS = 15000;

    // These en-US examples fix the exact text and UTF-16 ranges independently
    // of the wizard's LocaleStore and LocaleHelper calls.
    private static final List<Example> EXAMPLES = Arrays.asList(
            new Example("", "en", "English", "English", 7, 0, true),
            new Example("", "en-US", "English (United States)", "English (United States)", 23, 0, true),
            new Example("", "ja", "日本語", "にほんご, Japanese", 4, 14, true),
            new Example("", "ja-JP", "日本語 (日本)", "にほんご (にほん), Japanese (Japan)", 10, 28, false),
            new Example("", "zh-Hans", "简体中文", "简体中文, Simplified Chinese", 4, 24, true),
            new Example("", "zh-Hant", "繁體中文", "繁體中文, Traditional Chinese", 4, 25, true),
            new Example("", "ar", "العربية", "العربية, Arabic", 7, 15, true),
            new Example("", "hi", "हिन्दी", "हिन्दी, Hindi", 6, 13, true),
            new Example("", "th", "ไทย", "ไทย, Thai", 3, 9, true),
            new Example("", "es", "Español", "Español, Spanish", 7, 16, true),
            new Example("", "es-US", "Español (Estados Unidos)",
                    "Español (Estados Unidos), Spanish (United States)", 24, 49, true),
            new Example("zh-Hans", "zh-Hans-CN", "中国", "中国, China", 2, 9, true));

    private final UiAutomation automation;
    private final Set<Locale> supported = new HashSet<>();
    private final Map<Locale, Set<Locale>> regionsByParent = new HashMap<>();
    private final Map<String, String> utterances = new HashMap<>();
    private final Set<Example> checkedExamples = new HashSet<>();

    private LocaleSpeechProbe(UiAutomation automation, Resources resources) {
        this.automation = automation;
        Locale uiLocale = resources.getConfiguration().getLocales().get(0);
        require(Locale.US.equals(uiLocale), "expected en-US resources, got " + uiLocale.toLanguageTag());

        // Read the same platform inventory as the picker without needing an
        // application context or a settings provider connection in app_process.
        int id = resources.getIdentifier("supported_locales", "array", "android");
        require(id != 0, "could not find the supported locale resource");
        for (String tag : resources.getStringArray(id)) {
            Locale locale = Locale.forLanguageTag(tag);
            if (locale.equals(Locale.forLanguageTag("en-XA")) || locale.equals(Locale.forLanguageTag("ar-XB"))) {
                continue;
            }
            supported.add(locale);
            if (!locale.getCountry().isEmpty()) {
                regionsByParent.computeIfAbsent(parentOf(locale), unused -> new HashSet<>()).add(locale);
            }
        }
    }

    private static Locale parentOf(Locale locale) {
        return new Locale.Builder().setLocale(locale).setRegion("").setUnicodeLocaleKeyword("nu", null).build();
    }

    private static final class Example {
        final String parent;
        final String tag;
        final String title;
        final String speech;
        final int nativeEnd;
        final int speechEnd;
        final boolean required;

        Example(String parent, String tag, String title, String speech,
                int nativeEnd, int speechEnd, boolean required) {
            this.parent = parent;
            this.tag = tag;
            this.title = title;
            this.speech = speech;
            this.nativeEnd = nativeEnd;
            this.speechEnd = speechEnd;
            this.required = required;
        }
    }

    private static final class RowSpeech {
        final Locale locale;
        final String nativeName;
        final String uiName;

        RowSpeech(Locale locale, String nativeName, String uiName) {
            this.locale = locale;
            this.nativeName = nativeName;
            this.uiName = uiName;
        }
    }

    private RowSpeech checkRow(Locale parent, String title, CharSequence speech) {
        require(speech instanceof Spanned, "locale row has no spanned description: " + title);
        Spanned text = (Spanned) speech;
        LocaleSpan[] spans = text.getSpans(0, text.length(), LocaleSpan.class);
        require(spans.length == 1 || spans.length == 2, "unexpected span count: " + title);
        // Span order returned by Spanned need not be its text order.
        LocaleSpan first = text.getSpanStart(spans[0]) == 0 ? spans[0] : spans[spans.length - 1];
        int nativeEnd = text.getSpanEnd(first);
        require(text.getSpanStart(first) == 0 && nativeEnd > 0 && nativeEnd <= text.length(),
                "native span is missing or out of bounds: " + title);
        require(first.getLocales().size() == 1, "native span must name one locale: " + title);
        Locale locale = first.getLocales().get(0);
        require(supported.contains(locale) || regionsByParent.containsKey(locale),
                "unsupported tag for " + title + ": " + locale.toLanguageTag());
        if (parent != null) {
            require(supported.contains(locale) && parent.equals(parentOf(locale)),
                    "region tag does not belong to " + parent.toLanguageTag() + ": " + locale.toLanguageTag());
        }

        String nativeSpeech = text.subSequence(0, nativeEnd).toString();
        String uiSpeech = "";
        if (spans.length == 1) {
            require(nativeEnd == text.length(), "unspanned text after the native name: " + title);
        } else {
            LocaleSpan second = first == spans[0] ? spans[1] : spans[0];
            int start = text.getSpanStart(second);
            require(start == nativeEnd + 2 && start < text.length() && text.getSpanEnd(second) == text.length(),
                    "UI span is missing, out of order or out of bounds: " + title);
            require(", ".contentEquals(text.subSequence(nativeEnd, start)), "missing name separator: " + title);
            require(second.getLocales().size() == 1 && Locale.US.equals(second.getLocales().get(0)),
                    "UI span must use en-US: " + title);
            uiSpeech = text.subSequence(start, text.length()).toString();
            require(!title.equalsIgnoreCase(uiSpeech), "repeated name: " + title);
        }

        String parentTag = parent == null ? "" : parent.toLanguageTag();
        String tag = locale.toLanguageTag();
        for (Example example : EXAMPLES) {
            if (example.parent.equals(parentTag) && example.tag.equals(tag)) {
                require(example.title.equals(title) && example.speech.contentEquals(text)
                                && example.nativeEnd == nativeEnd
                                && example.speechEnd == (spans.length == 1 ? 0 : text.length()),
                        "unexpected fixed example " + tag + ": " + title + " / " + text);
                checkedExamples.add(example);
                return new RowSpeech(locale, nativeSpeech, uiSpeech);
            }
        }
        require(title.equals(nativeSpeech), "native speech loses visible title information: " + title + " / " + text);
        return new RowSpeech(locale, nativeSpeech, uiSpeech);
    }

    private List<AccessibilityNodeInfo> titles() {
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null || !WIZARD.contentEquals(root.getPackageName())) {
            return Collections.emptyList();
        }
        return root.findAccessibilityNodeInfosByViewId(TITLE_ID).stream()
                .filter(node -> node.isVisibleToUser() && node.getText() != null && node.getText().length() > 0)
                .collect(Collectors.toList());
    }

    private static List<String> viewport(List<AccessibilityNodeInfo> titles) {
        List<String> positions = new ArrayList<>();
        Rect bounds = new Rect();
        for (AccessibilityNodeInfo title : titles) {
            title.getBoundsInScreen(bounds);
            positions.add(title.getText() + " " + bounds.toShortString());
        }
        return positions;
    }

    private List<AccessibilityNodeInfo> changedFrom(List<String> before) {
        long deadline = SystemClock.uptimeMillis() + CHANGE_MS;
        do {
            List<AccessibilityNodeInfo> titles = titles();
            if (!titles.isEmpty() && !viewport(titles).equals(before)) {
                try {
                    automation.waitForIdle(300, 5000);
                } catch (TimeoutException error) {
                    throw new AssertionError("locale list did not settle", error);
                }
                titles = titles();
                if (!titles.isEmpty() && !viewport(titles).equals(before)) {
                    return titles;
                }
            }
            SystemClock.sleep(100);
        } while (SystemClock.uptimeMillis() < deadline);
        throw new AssertionError("no locale list change from " + before);
    }

    private static AccessibilityNodeInfo ancestor(AccessibilityNodeInfo node, boolean scroll) {
        while (node != null && !(scroll ? node.isScrollable() : node.isClickable())) {
            node = node.getParent();
        }
        return node;
    }

    // A null target checks a complete list. A target opens a region list.
    private Set<Locale> scan(Locale parent, Locale target) {
        Set<Locale> seen = new LinkedHashSet<>();
        Set<String> observedTitles = new HashSet<>();
        Set<String> rejectedTitles = new HashSet<>();
        Map<Locale, String> titlesByTag = new HashMap<>();
        List<AccessibilityNodeInfo> titles = changedFrom(Collections.emptyList());
        for (int page = 0; page < MAX_PAGES; page++) {
            List<String> before = viewport(titles);
            for (AccessibilityNodeInfo node : titles) {
                String label = node.getText().toString();
                if (target == null && observedTitles.add(label)) {
                    System.out.printf("LOCALE SPEECH OBSERVED\t%s\t%s%n",
                            parent == null ? "" : parent.toLanguageTag(), label);
                }
                AccessibilityNodeInfo row = ancestor(node, false);
                require(row != null, "locale row is not clickable: " + label);
                CharSequence speech = row.getContentDescription();
                RowSpeech spoken;
                try {
                    spoken = checkRow(parent, label, speech);
                } catch (AssertionError error) {
                    if (target != null) {
                        throw error;
                    }
                    if (rejectedTitles.add(label)) {
                        System.out.println("LOCALE SPEECH ASSERTION: " + error.getMessage());
                    }
                    continue;
                }
                Locale locale = spoken.locale;
                String priorTitle = titlesByTag.putIfAbsent(locale, label);
                require(priorTitle == null || label.equals(priorTitle),
                        "locale tag appears under different titles: " + priorTitle + " / " + label);
                String other = utterances.putIfAbsent(speech.toString(), label);
                require(other == null || label.equals(other), "different titles have identical speech: "
                        + other + " / " + label);
                if (target == null && seen.add(locale)) {
                    System.out.printf("LOCALE SPEECH ROW\t%s\t%s\t%s\t%s\ten-US\t%s%n",
                            parent == null ? "" : parent.toLanguageTag(), locale.toLanguageTag(), label,
                            spoken.nativeName, spoken.uiName);
                }
                if (locale.equals(target)) {
                    require(row.performAction(AccessibilityNodeInfo.ACTION_CLICK), "could not open " + label);
                    changedFrom(before);
                    return seen;
                }
            }
            AccessibilityNodeInfo list = ancestor(titles.get(0), true);
            if (list == null || !list.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) {
                require(target == null, "could not find " + target);
                require(rejectedTitles.isEmpty(),
                        rejectedTitles.size() + " of " + observedTitles.size() + " observed rows failed speech assertions");
                return seen;
            }
            titles = changedFrom(before);
        }
        throw new AssertionError("locale list exceeded " + MAX_PAGES + " pages");
    }

    private void check() {
        Set<Locale> languages = scan(null, null);
        rewind();
        int regionLists = 0;
        int regionRows = 0;
        for (Locale language : languages) {
            Set<Locale> expected = regionsByParent.getOrDefault(language, Collections.emptySet());
            if (expected.size() <= 1) {
                continue;
            }
            scan(null, language);
            Set<Locale> regions = scan(language, null);
            require(expected.equals(regions), "incomplete regions for " + language.toLanguageTag()
                    + ": expected " + expected + ", got " + regions);
            List<String> before = viewport(titles());
            require(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK),
                    "could not return from " + language.toLanguageTag());
            changedFrom(before);
            regionLists++;
            regionRows += regions.size();
        }
        for (Example example : EXAMPLES) {
            require(!example.required || checkedExamples.contains(example), "missing fixed example " + example.tag);
        }
        require(regionLists > 0, "the locale catalog has no expandable languages");
        System.out.printf("LOCALE SPEECH PASS: %d language rows, %d region rows in %d lists%n",
                languages.size(), regionRows, regionLists);
    }

    private void rewind() {
        List<AccessibilityNodeInfo> titles = changedFrom(Collections.emptyList());
        for (int page = 0; page < MAX_PAGES; page++) {
            AccessibilityNodeInfo list = ancestor(titles.get(0), true);
            if (list == null || !list.performAction(AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)) {
                return;
            }
            titles = changedFrom(viewport(titles));
        }
        throw new AssertionError("could not return to the top of the language list");
    }

    private static void require(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    public static void main(String[] args) {
        try {
            run();
        } catch (Exception | AssertionError error) {
            // RuntimeInit otherwise reports an uncaught app_process exception
            // to logcat and adb may only receive "Killed".
            error.printStackTrace(System.err);
            System.out.println("LOCALE SPEECH FAIL: " + error.getMessage());
            System.exit(1);
        }
    }

    private static void run() throws Exception {
        System.out.println("LOCALE SPEECH START: connecting UiAutomation");
        // AccessibilityInteractionClient needs the main looper even though
        // UiAutomation dispatches its callbacks on the receiver thread.
        Looper.prepareMainLooper();
        HandlerThread receiver = new HandlerThread("locale-speech");
        receiver.start();
        UiAutomation automation = null;
        boolean connected = false;
        try {
            Class<?> connectionType = Class.forName("android.app.IUiAutomationConnection");
            Object connection = Class.forName("android.app.UiAutomationConnection").getConstructor().newInstance();
            automation = UiAutomation.class.getConstructor(Looper.class, connectionType)
                    .newInstance(receiver.getLooper(), connection);
            UiAutomation.class.getMethod("connect").invoke(automation);
            connected = true;
            AccessibilityServiceInfo info = automation.getServiceInfo();
            info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS;
            automation.setServiceInfo(info);
            System.out.println("LOCALE SPEECH READY: reading the active wizard");
            new LocaleSpeechProbe(automation, Resources.getSystem()).check();
        } finally {
            try {
                if (connected) {
                    UiAutomation.class.getMethod("disconnect").invoke(automation);
                }
            } finally {
                receiver.quitSafely();
            }
        }
    }
}
