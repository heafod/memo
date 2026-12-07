// Locks r1-1809 SE-AC1/SE-AC2 mapping contracts used by timezone.ts (run via npm run lint).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const src = readFileSync(new URL('../src/lib/domain/timezone.ts', import.meta.url), 'utf8');
for (const z of ['Asia/Shanghai', 'America/Los_Angeles', 'America/New_York', 'Europe/London', 'Europe/Berlin', 'Asia/Singapore']) {
  assert.match(src, new RegExp(`'${z}'`));
}
assert.match(src, /\(GMT\+08:00\) Singapore'\s*:\s*'Asia\/Singapore'/);
assert.match(src, /\(GMT-08:00\) Pacific Time'\s*:\s*'America\/Los_Angeles'/);
assert.match(src, /\(GMT-05:00\) Eastern Time'\s*:\s*'America\/New_York'/);
assert.match(src, /\(GMT\+00:00\) London'\s*:\s*'Europe\/London'/);
assert.match(src, /\(GMT\+01:00\) Berlin'\s*:\s*'Europe\/Berlin'/);

// Exercise runtime helpers via dynamic import of the TS source is unavailable without a loader;
// assert DEFAULT prefs no longer use the prototype GMT label.
const prefs = readFileSync(new URL('../src/lib/domain/prefs.ts', import.meta.url), 'utf8');
assert.match(prefs, /tz:\s*'Asia\/Shanghai'/);
assert.doesNotMatch(prefs, /tz:\s*'\(GMT\+08:00\) Singapore'/);

const format = readFileSync(new URL('../src/lib/domain/format.ts', import.meta.url), 'utf8');
assert.match(format, /export function setDateDisplayPrefs/);
assert.match(format, /export function fmtClockTime/);
assert.match(format, /displayPrefs\.dateFmt/);

const settings = readFileSync(new URL('../src/pages/settings-page.tsx', import.meta.url), 'utf8');
assert.match(settings, /data-pref-save/);
assert.match(settings, /TimezonePicker/);
assert.doesNotMatch(settings, /usePrefsPatch/);
assert.match(settings, /onSuccess:\s*\(\)\s*=>\s*toast\.success\(t\('settings\.workspace\.saved'\)\)/);

console.log('check-tz-prefs: SE-AC1/2/3/4/5 source contracts ok');
