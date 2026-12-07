import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { setDateDisplayPrefs } from '@/lib/domain/format';
import { applyPrefsToDom, mergePrefs, prefsLang, type PrefsData } from '@/lib/domain/prefs';
import { resolveTimeZone } from '@/lib/domain/timezone';
import { usePreferences } from '@/lib/query/entities';

/** Sync server prefs to DOM data-* attrs, i18n language, and date/time display (R7 / R8 / SE-AC5). */
export function PrefsApplier() {
  const prefs = usePreferences() as PrefsData;
  const { i18n } = useTranslation();

  useEffect(() => {
    const merged = mergePrefs(prefs);
    applyPrefsToDom(merged);
    const lng = prefsLang(merged);
    if (i18n.language !== lng) void i18n.changeLanguage(lng);
    const tz = resolveTimeZone(merged.tz) ?? 'Asia/Shanghai';
    setDateDisplayPrefs({
      dateFmt: merged.dateFmt ?? 'MMM d',
      timeFmt: merged.timeFmt === '24' ? '24' : '12',
      tz,
    });
  }, [prefs, i18n]);

  useEffect(() => {
    const merged = mergePrefs(prefs);
    if ((merged.theme ?? 'system') !== 'system') return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => applyPrefsToDom(mergePrefs(prefs));
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, [prefs]);

  return null;
}
