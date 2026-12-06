/* SPDX-License-Identifier: Apache-2.0 */

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.content.Context;
import android.graphics.Rect;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Spanned;
import android.text.style.LocaleSpan;
import android.view.accessibility.AccessibilityNodeInfo;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.TimeoutException;
import java.util.stream.Collectors;

/** Runs from app_process as the shell on a fresh proof guest. */
public final class LocaleSpeechProbe {
    private static final String WIZARD = "org.lineageos.setupwizard";
    private static final String TITLE_ID = WIZARD + ":id/sud_items_title";
    private static final int MAX_PAGES = 160;
    private static final long CHANGE_MS = 15000;

    private final UiAutomation automation;
    private final Catalog catalog;
    private final Locale uiLocale;

    private LocaleSpeechProbe(UiAutomation automation, Context context) throws Exception {
        this.automation = automation;
        catalog = new Catalog(context);
        uiLocale = context.getResources().getConfiguration().getLocales().get(0);
        Locale.setDefault(uiLocale);
    }

    // Use the guest's locale catalog and ICU so the test covers the image's actual row set.
    // Internal framework APIs are reached by the shell at runtime, which keeps the probe
    // buildable against the public SDK jar.
    private static final class Catalog {
        private final Context context;
        private final Method level;
        private final Method locale;
        private final Method nativeLanguage;
        private final Method nativeCountry;
        private final Method uiLanguage;
        private final Method uiCountry;

        Catalog(Context context) throws Exception {
            this.context = context;
            Class<?> store = Class.forName("com.android.internal.app.LocaleStore");
            Class<?> info = Class.forName("com.android.internal.app.LocaleStore$LocaleInfo");
            level = store.getMethod("getLevelLocales", Context.class, Set.class, info, boolean.class);
            locale = info.getMethod("getLocale");
            nativeLanguage = info.getMethod("getFullNameNative");
            nativeCountry = info.getMethod("getFullCountryNameNative");
            uiLanguage = info.getMethod("getFullNameInUiLanguage");
            uiCountry = Class.forName("com.android.internal.app.LocaleHelper")
                    .getMethod("getDisplayCountry", Locale.class, Locale.class);
        }

        List<Choice> choices(Object parent, Locale uiLocale) throws Exception {
            List<Choice> result = new ArrayList<>();
            for (Object info : (Set<?>) level.invoke(null, context, Collections.emptySet(), parent, true)) {
                Locale tag = (Locale) locale.invoke(info);
                if (tag.equals(Locale.forLanguageTag("en-XA")) || tag.equals(Locale.forLanguageTag("ar-XB"))) {
                    continue;
                }
                boolean region = parent != null;
                String label = (String) (region ? nativeCountry : nativeLanguage).invoke(info);
                String ui = (String) (region ? uiCountry.invoke(null, tag, uiLocale) : uiLanguage.invoke(info));
                String nativeSpeech = !region && tag.getLanguage().equals("ja") ? "にほんご" : label;
                result.add(new Choice(info, tag, label, nativeSpeech, label.equalsIgnoreCase(ui) ? "" : ui));
            }
            return result;
        }
    }

    private static final class Choice {
        final Object info;
        final Locale tag;
        final String label;
        final String nativeSpeech;
        final String uiSpeech;

        Choice(Object info, Locale tag, String label, String nativeSpeech, String uiSpeech) {
            this.info = info;
            this.tag = tag;
            this.label = label;
            this.nativeSpeech = nativeSpeech;
            this.uiSpeech = uiSpeech;
        }

        boolean matches(Spanned description, Locale uiLocale) {
            String expected = uiSpeech.isEmpty() ? nativeSpeech : nativeSpeech + ", " + uiSpeech;
            if (!expected.contentEquals(description)) {
                return false;
            }
            LocaleSpan[] spans = description.getSpans(0, description.length(), LocaleSpan.class);
            if (spans.length != (uiSpeech.isEmpty() ? 1 : 2)) {
                return false;
            }
            boolean nativeTagged = false;
            boolean uiTagged = false;
            for (LocaleSpan span : spans) {
                int start = description.getSpanStart(span);
                int end = description.getSpanEnd(span);
                nativeTagged |= start == 0 && end == nativeSpeech.length() && matchesTag(span, tag);
                uiTagged |= start == nativeSpeech.length() + 2 && end == expected.length()
                        && matchesTag(span, uiLocale);
            }
            return nativeTagged && (uiSpeech.isEmpty() || uiTagged);
        }

        private static boolean matchesTag(LocaleSpan span, Locale locale) {
            return span.getLocales().size() == 1 && locale.equals(span.getLocales().get(0));
        }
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

    // A null target checks a complete list. A target opens the region list for that language.
    private void scan(List<Choice> expected, Choice target, String parentTag) {
        require(!expected.isEmpty(), "the guest locale catalog has an empty list");
        Set<Choice> remaining = new HashSet<>(expected);
        List<AccessibilityNodeInfo> titles = changedFrom(Collections.emptyList());
        for (int page = 0; page < MAX_PAGES; page++) {
            List<String> before = viewport(titles);
            for (AccessibilityNodeInfo title : titles) {
                String label = title.getText().toString();
                AccessibilityNodeInfo row = ancestor(title, false);
                require(row != null, "locale row is not clickable: " + label);
                CharSequence speech = row.getContentDescription();
                require(speech instanceof Spanned, "locale row has no spanned description: " + label);
                Choice found = expected.stream()
                        .filter(choice -> choice.label.equals(label) && choice.matches((Spanned) speech, uiLocale))
                        .findFirst().orElseThrow(() -> new AssertionError(
                                "unexpected visible title, spoken text or spans: " + label + " / " + speech));
                if (remaining.remove(found) && target == null) {
                    System.out.printf("LOCALE SPEECH ROW\t%s\t%s\t%s\t%s\t%s\t%s%n",
                            parentTag, found.tag.toLanguageTag(), found.label, found.nativeSpeech,
                            uiLocale.toLanguageTag(), found.uiSpeech);
                }
                if (found == target) {
                    require(row.performAction(AccessibilityNodeInfo.ACTION_CLICK), "could not open " + label);
                    changedFrom(before);
                    return;
                }
            }
            AccessibilityNodeInfo list = ancestor(titles.get(0), true);
            if (list == null || !list.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) {
                if (target != null) {
                    throw new AssertionError("could not find " + target.label);
                }
                require(remaining.isEmpty(), "unseen locale rows: " + remaining.stream()
                        .map(choice -> choice.tag.toLanguageTag()).sorted().collect(Collectors.toList()));
                return;
            }
            titles = changedFrom(before);
        }
        throw new AssertionError("locale list exceeded " + MAX_PAGES + " pages");
    }

    private void check() throws Exception {
        List<Choice> languages = catalog.choices(null, uiLocale);
        scan(languages, null, "");
        rewind();
        int regionLists = 0;
        int regionRows = 0;
        for (Choice language : languages) {
            List<Choice> regions = catalog.choices(language.info, uiLocale);
            if (regions.size() <= 1) {
                continue;
            }
            scan(languages, language, "");
            scan(regions, null, language.tag.toLanguageTag());
            List<String> before = viewport(titles());
            require(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK),
                    "could not return from " + language.label);
            changedFrom(before);
            regionLists++;
            regionRows += regions.size();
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

    public static void main(String[] args) throws Exception {
        Looper.prepareMainLooper();
        Class<?> threadClass = Class.forName("android.app.ActivityThread");
        Object thread = threadClass.getMethod("systemMain").invoke(null);
        Context context = (Context) threadClass.getMethod("getSystemContext").invoke(thread);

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
            new LocaleSpeechProbe(automation, context).check();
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
