/** IANA 时区列表、旧原型标签映射与校验（R7 / r1-1809 SE-AC1–SE-AC2）。 */

/** 至少覆盖规格要求的地理范围；运行时若支持则并入完整 IANA 列表。 */
export const REQUIRED_TIMEZONES = ['Asia/Shanghai', 'America/Los_Angeles', 'America/New_York', 'Europe/London', 'Europe/Berlin', 'Asia/Singapore'] as const;

/** 产品默认值与原型仍可能出现的 GMT 标签 → IANA。 */
export const LEGACY_TZ_LABELS: Readonly<Record<string, string>> = {
  '(GMT+08:00) Singapore': 'Asia/Singapore',
  '(GMT-08:00) Pacific Time': 'America/Los_Angeles',
  '(GMT-05:00) Eastern Time': 'America/New_York',
  '(GMT+00:00) London': 'Europe/London',
  '(GMT+01:00) Berlin': 'Europe/Berlin',
};

const FALLBACK_ZONE_SET = new Set<string>([
  ...REQUIRED_TIMEZONES,
  'UTC',
  'Asia/Tokyo',
  'Asia/Hong_Kong',
  'Asia/Taipei',
  'Australia/Sydney',
  'America/Chicago',
  'America/Denver',
  'America/Sao_Paulo',
  'Europe/Paris',
  'Europe/Moscow',
  'Africa/Cairo',
  'Pacific/Auckland',
]);

let cachedZones: string[] | null = null;

export function listTimeZones(): string[] {
  if (cachedZones) return cachedZones;
  let zones: string[] = [];
  try {
    const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
    if (typeof intl.supportedValuesOf === 'function') {
      zones = intl.supportedValuesOf('timeZone');
    }
  } catch {
    zones = [];
  }
  if (!zones.length) zones = [...FALLBACK_ZONE_SET];
  for (const z of REQUIRED_TIMEZONES) {
    if (!zones.includes(z)) zones.push(z);
  }
  zones = [...new Set(zones)].sort((a, b) => a.localeCompare(b));
  cachedZones = zones;
  return zones;
}

export function isValidTimeZone(id: string | null | undefined): boolean {
  if (!id) return false;
  try {
    Intl.DateTimeFormat('en-US', { timeZone: id }).format(new Date());
    return true;
  } catch {
    return false;
  }
}

/**
 * 将已存值解析为可预选的 IANA。
 * - 合法 IANA → 原样
 * - 已知 GMT 标签 → 对应 IANA
 * - 无法识别 → null（调用方须提示重选，不得假装有效）
 */
export function resolveTimeZone(raw: string | null | undefined): string | null {
  const v = (raw ?? '').trim();
  if (!v) return null;
  if (isValidTimeZone(v)) return v;
  const mapped = LEGACY_TZ_LABELS[v];
  if (mapped && isValidTimeZone(mapped)) return mapped;
  return null;
}

/** 控件默认：有效已存值，否则 Asia/Shanghai。无法识别的旧值返回 null，由 UI 提示重选。 */
export function timezoneControlValue(raw: string | null | undefined): { value: string; unrecognized: boolean } {
  const v = (raw ?? '').trim();
  if (!v) return { value: 'Asia/Shanghai', unrecognized: false };
  const resolved = resolveTimeZone(v);
  if (resolved) return { value: resolved, unrecognized: false };
  return { value: '', unrecognized: true };
}
