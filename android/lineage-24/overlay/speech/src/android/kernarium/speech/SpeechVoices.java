// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import java.util.List;
import java.util.Locale;
import java.util.MissingResourceException;

final class SpeechVoices {
    static final Locale DEFAULT = Locale.US;
    private static final String SUFFIX = "-x-espeak";

    // Primary languages in the pinned eSpeak NG Android voice data. eSpeak exposes
    // only the locales with both ISO3 codes and applies these Android locale fixes.
    private static final String LANGUAGES = """
            ab af am an ar as az ba be bg bn bpy bs ca ca-ba ca-nw ca-va chr-US-Qaaa-x-west cmn
            cmn-latn-pinyin crh cs cv cy da de el en-029 en-gb en-gb-scotland en-gb-x-gbclan
            en-gb-x-gbcwmd en-gb-x-rp en-shaw en-us en-us-nyc eo es es-419 et eu fa fa-latn fi fo
            fr-be fr-ch fr-fr ga gd gn grc gu hak haw he hi hr ht hu hy hyw ia id io is it ja jbo ka
            kaa kk kl kn ko kok ku ky la lb lfn lij lt ltg lv mi mk ml mn mr ms mt mto my nb nci ne nl
            nog om or pa pap piqd pl ps ps-x-northwest ps-x-southeast ps-x-yusufzai pt pt-br py qdb qu
            quc qya ro ru ru-cl ru-lv rup sd shn si sjn sk sl smj sq sr sv sw ta te th ti tk tn tr tt
            ug uk ur uz vi vi-vn-x-central vi-vn-x-south xex yue
            """;

    static final List<Locale> LOCALES = List.of(LANGUAGES.strip().split("\\s+")).stream()
            .map(SpeechVoices::espeakLocale).filter(SpeechVoices::hasIsoCodes).distinct().toList();

    @SuppressWarnings("deprecation") // Android TTS uses the legacy language/country/variant triple.
    private static Locale espeakLocale(String language) {
        return switch (language) {
            case "cmn" -> Locale.CHINESE;
            case "en-029" -> new Locale("en", "JM");
            case "es-419" -> new Locale("es", "MX");
            case "hy-arevmda" -> new Locale("hy", "AM", "arevmda");
            case "yue" -> Locale.forLanguageTag("zh-HK");
            default -> {
                String[] parts = language.split("-");
                yield switch (parts.length) {
                    case 1 -> new Locale(parts[0]);
                    case 2 -> new Locale(parts[0], parts[1]);
                    case 3 -> new Locale(parts[0], parts[1], parts[2]);
                    case 4 -> new Locale(parts[0], parts[1], parts[3]);
                    default -> null;
                };
            }
        };
    }

    private static boolean hasIsoCodes(Locale locale) {
        if (locale == null) {
            return false;
        }
        try {
            return !locale.getISO3Language().isEmpty()
                    && (locale.getCountry().isEmpty() || !locale.getISO3Country().isEmpty());
        } catch (MissingResourceException ignored) {
            return false;
        }
    }

    static String name(Locale locale) {
        return locale.toLanguageTag() + SUFFIX;
    }

    static Locale byName(String name) {
        for (Locale locale : LOCALES) {
            if (name(locale).equals(name)) {
                return locale;
            }
        }
        return null;
    }

    static Locale match(String language, String country, String variant) {
        Locale best = null;
        int score = -1;
        for (Locale locale : LOCALES) {
            int match = match(locale, language, country, variant);
            if (match > score || (match > 0 && match == score && locale.equals(DEFAULT))) {
                best = locale;
                score = match;
            }
        }
        return best;
    }

    static int availability(String language, String country, String variant) {
        Locale locale = match(language, country, variant);
        return locale == null ? -2 : match(locale, language, country, variant);
    }

    private static int match(Locale locale, String language, String country, String variant) {
        if (!locale.getISO3Language().equals(language) && !locale.getLanguage().equals(language)) {
            return -2; // LANG_NOT_SUPPORTED
        }
        if (country == null || country.isEmpty()
                || (!locale.getISO3Country().equals(country) && !locale.getCountry().equals(country))) {
            return 0; // LANG_AVAILABLE
        }
        return variant != null && !variant.isEmpty() && locale.getVariant().equalsIgnoreCase(variant)
                ? 2 : 1; // LANG_COUNTRY_VAR_AVAILABLE or LANG_COUNTRY_AVAILABLE
    }
}
