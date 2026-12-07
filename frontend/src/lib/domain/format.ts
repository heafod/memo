import type { TFunction } from 'i18next';
import { diffDays, parseDate, today, weekdayKey } from './dates';
import { isValidTimeZone } from './timezone';

// 日期显示（按原型 core/utils.js fmtDate / relDate / ago；r1-1809 SE-AC5 跟随已存偏好）

export type DateDisplayPrefs = {
  dateFmt: string;
  timeFmt: '12' | '24';
  tz: string;
};

const DEFAULT_DISPLAY: DateDisplayPrefs = {
  dateFmt: 'MMM d',
  timeFmt: '12',
  tz: 'Asia/Shanghai',
};

let displayPrefs: DateDisplayPrefs = { ...DEFAULT_DISPLAY };

/** PrefsApplier 在偏好变更时同步，供 fmtDate / fmtClockTime 读取。 */
export function setDateDisplayPrefs(partial: Partial<DateDisplayPrefs>): void {
  const next = { ...displayPrefs, ...partial };
  if (!isValidTimeZone(next.tz)) next.tz = DEFAULT_DISPLAY.tz;
  if (next.timeFmt !== '12' && next.timeFmt !== '24') next.timeFmt = DEFAULT_DISPLAY.timeFmt;
  if (!next.dateFmt) next.dateFmt = DEFAULT_DISPLAY.dateFmt;
  displayPrefs = next;
}

export function getDateDisplayPrefs(): DateDisplayPrefs {
  return displayPrefs;
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

/** 在偏好时区下取年月日（失败则回退本地）。 */
export function zonedYmd(d: Date, tz: string = displayPrefs.tz): { y: number; m: number; day: number } {
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone: tz,
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
    }).formatToParts(d);
    const num = (type: string) => Number(parts.find(p => p.type === type)?.value ?? NaN);
    const y = num('year');
    const m = num('month');
    const day = num('day');
    if (!Number.isFinite(y) || !Number.isFinite(m) || !Number.isFinite(day)) throw new Error('bad parts');
    return { y, m, day };
  } catch {
    return { y: d.getFullYear(), m: d.getMonth() + 1, day: d.getDate() };
  }
}

function todayYmdInTz(tz: string = displayPrefs.tz): { y: number; m: number; day: number } {
  return zonedYmd(new Date(), tz);
}

function formatByDateFmt(t: TFunction, y: number, m: number, day: number, withYear: boolean, dateFmt: string): string {
  switch (dateFmt) {
    case 'yyyy-MM-dd':
      return `${y}-${pad2(m)}-${pad2(day)}`;
    case 'MM/dd/yyyy':
      return `${pad2(m)}/${pad2(day)}/${y}`;
    case 'dd/MM/yyyy':
      return `${pad2(day)}/${pad2(m)}/${y}`;
    case 'MMM d':
    default: {
      const ty = todayYmdInTz();
      return withYear || y !== ty.y ? t('date.yearMonthDay', { y, m, d: day }) : t('date.monthDay', { m, d: day });
    }
  }
}

/** withYear：总是带年份（原型 fmtDate(d, true)）。日期字符串按民用日；Date/时间戳按偏好时区取日。 */
export function fmtDate(t: TFunction, s: string | Date | null | undefined, withYear = false): string {
  if (s == null || s === '') return '';
  let y: number;
  let m: number;
  let day: number;
  if (typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s)) {
    const d = parseDate(s);
    if (!d) return '';
    y = d.getFullYear();
    m = d.getMonth() + 1;
    day = d.getDate();
  } else {
    const d = typeof s === 'string' ? new Date(s) : s;
    if (!d || Number.isNaN(d.getTime())) return '';
    ({ y, m, day } = zonedYmd(d));
  }
  return formatByDateFmt(t, y, m, day, withYear, displayPrefs.dateFmt);
}

/** 将已存 HH:mm（24h）按 timeFmt 偏好展示。 */
export function fmtClockTime(hhmm: string | null | undefined): string {
  if (!hhmm) return '';
  const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm.trim());
  if (!m) return hhmm;
  let h = Number(m[1]);
  const min = m[2];
  if (!Number.isFinite(h) || h < 0 || h > 23) return hhmm;
  if (displayPrefs.timeFmt === '24') return `${pad2(h)}:${min}`;
  const suffix = h >= 12 ? 'PM' : 'AM';
  h = h % 12;
  if (h === 0) h = 12;
  return `${h}:${min} ${suffix}`;
}

export function relDate(t: TFunction, s: string | null | undefined): string {
  const d = parseDate(s);
  if (!d) return '';
  const n = Math.round((d.getTime() - today().getTime()) / 864e5);
  if (n === 0) return t('date.today');
  if (n === 1) return t('date.tomorrow');
  if (n === -1) return t('date.yesterday');
  if (n > 1 && n < 7) return t(`date.weekday.${weekdayKey(d)}`);
  return fmtDate(t, d);
}

export function timeAgo(t: TFunction, iso: string | null | undefined): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  const m = Math.round((Date.now() - ts) / 6e4);
  if (m < 1) return t('date.justNow');
  if (m < 60) return t('date.minutesAgo', { n: m });
  const h = Math.round(m / 60);
  if (h < 24) return t('date.hoursAgo', { n: h });
  const d = Math.round(h / 24);
  if (d < 7) return t('date.daysAgo', { n: d });
  return fmtDate(t, new Date(ts));
}

export function fileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

/** 动态按天分桶（原型 dayBucket）：今天 / 昨天 / 本周 / 更早。 */
export function dayBucket(t: TFunction, iso: string | null | undefined): string {
  if (!iso) return t('date.bucket.earlier');
  const d = new Date(iso);
  const n = diffDays(d, today());
  if (n === 0) return t('date.bucket.today');
  if (n === -1) return t('date.bucket.yesterday');
  if (n > -7) return t('date.bucket.thisWeek');
  return t('date.bucket.earlier');
}
