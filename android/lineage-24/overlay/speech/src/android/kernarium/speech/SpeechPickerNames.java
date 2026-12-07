// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import android.content.Context;
import android.os.LocaleList;
import com.android.internal.app.LocaleStore;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

final class SpeechPickerNames {
    private final Context context;
    private Map<String, Locale> names;

    SpeechPickerNames(Context context) {
        this.context = context;
    }

    synchronized Locale find(String name) {
        if (names == null) {
            names = load(context);
        }
        return names.get(name);
    }

    static Map<String, Locale> load(Context context) {
        // Follow the Setup Wizard's translated locale levels and native labels.
        var names = new HashMap<String, Locale>();
        var ambiguous = new HashSet<String>();
        for (var language : LocaleStore.getLevelLocales(context, Set.of(), null, true)) {
            Locale locale = language.getLocale();
            if (LocaleList.isPseudoLocale(locale)) {
                continue;
            }
            add(names, ambiguous, language.getFullNameNative(), locale);
            if (!locale.getCountry().isEmpty()) {
                continue;
            }
            for (var region : LocaleStore.getLevelLocales(context, Set.of(), language, true)) {
                if (!LocaleList.isPseudoLocale(region.getLocale())) {
                    add(names, ambiguous, region.getFullCountryNameNative(), region.getLocale());
                }
            }
        }
        ambiguous.forEach(names::remove);
        return Map.copyOf(names);
    }

    private static void add(Map<String, Locale> names, Set<String> ambiguous, String label, Locale locale) {
        String key = SpeechLanguages.normalizeName(label);
        if (!key.isEmpty()) {
            Locale previous = names.putIfAbsent(key, locale);
            if (previous != null && !previous.equals(locale)) {
                ambiguous.add(key);
            }
        }
    }
}
