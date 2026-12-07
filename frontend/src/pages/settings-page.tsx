import {
  Building2,
  Check,
  Clock,
  FolderKanban,
  KeyRound,
  Languages,
  Minus,
  Monitor,
  Moon,
  Palette,
  Shield,
  Sparkles,
  SlidersHorizontal,
  Sun,
  User,
  Users,
  UsersRound,
  Keyboard,
} from 'lucide-react';
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, Navigate, useNavigate, useParams } from 'react-router';
import { toast } from 'sonner';
import { ApiError } from '@/lib/api/client';
import { NotFoundState } from '@/components/app/error-states';
import { ProjectIcon } from '@/components/app/domain-ui';
import { useProjectLifecycle } from '@/components/app/project-lifecycle';
import { useShortcutsDialog } from '@/components/app/shortcuts-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Toggle } from '@/components/ui/toggle';
import { Command, CommandEmpty, CommandInput, CommandItem, CommandList } from '@/components/ui/command';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { ROLES, type Role } from '@/lib/domain/constants';
import {
  ACCENTS,
  type AccentPref,
  type DensityPref,
  type MotionPref,
  applyPrefsToDom,
  mergePrefs,
  type PrefsData,
  type ThemePref,
  type WorkspacePref,
} from '@/lib/domain/prefs';
import { listTimeZones, timezoneControlValue } from '@/lib/domain/timezone';
import { useMeId, useMembers, usePreferences } from '@/lib/query/entities';
import { useChangePassword, useUpdateMember, useUpdatePreferences } from '@/lib/query/mutations';
import { useVisibleProjects } from '@/lib/query/visibility';
import { cn } from '@/lib/utils';

/**
 * Settings (R7 / R8 / r1-1809). Nav: General / Personal / Security / Workspace per checklist.
 * Preference writes require confirm/save (direction B). No Danger / Billing / notification sections; unknown sec -> in-place 404.
 */

type Sec =
  | 'appearance'
  | 'language'
  | 'datetime'
  | 'profile'
  | 'preferences'
  | 'shortcuts'
  | 'password'
  | 'members'
  | 'teams'
  | 'projects'
  | 'permissions'
  | 'workspace'
  | 'assist';

const SET_NAV: { section: 'general' | 'personal' | 'security' | 'workspace'; items: { id: Sec; icon: typeof Palette }[] }[] = [
  {
    section: 'general',
    items: [
      { id: 'appearance', icon: Palette },
      { id: 'language', icon: Languages },
      { id: 'datetime', icon: Clock },
    ],
  },
  {
    section: 'personal',
    items: [
      { id: 'profile', icon: User },
      { id: 'preferences', icon: SlidersHorizontal },
      { id: 'shortcuts', icon: Keyboard },
    ],
  },
  {
    section: 'security',
    items: [{ id: 'password', icon: KeyRound }],
  },
  {
    section: 'workspace',
    items: [
      { id: 'workspace', icon: Building2 },
      { id: 'members', icon: Users },
      { id: 'teams', icon: UsersRound },
      { id: 'projects', icon: FolderKanban },
      { id: 'permissions', icon: Shield },
      { id: 'assist', icon: Sparkles },
    ],
  },
];

const VALID = new Set<string>(SET_NAV.flatMap(g => g.items.map(i => i.id)));

const THEME_OPTS: { id: ThemePref; icon: typeof Sun; label: 'settings.appearance.light' | 'settings.appearance.dark' | 'settings.appearance.system' }[] = [
  { id: 'light', icon: Sun, label: 'settings.appearance.light' },
  { id: 'dark', icon: Moon, label: 'settings.appearance.dark' },
  { id: 'system', icon: Monitor, label: 'settings.appearance.system' },
];
const DATE_FMTS = ['MMM d', 'yyyy-MM-dd', 'MM/dd/yyyy', 'dd/MM/yyyy'] as const;
const AVATAR_COLORS = ['#3B82C4', '#5A67D8', '#23918A', '#C54B78', '#C48A1E', '#2F2E2A'] as const;

type PermKey = 'view' | 'comment' | 'editTasks' | 'createProjects' | 'invite' | 'manageRoles' | 'workspaceSettings' | 'billing' | 'deleteWorkspace';
const PERMS: [PermKey, boolean, boolean, boolean, boolean][] = [
  ['view', true, true, true, true],
  ['comment', true, true, true, true],
  ['editTasks', true, true, true, false],
  ['createProjects', true, true, true, false],
  ['invite', true, true, false, false],
  ['manageRoles', true, true, false, false],
  ['workspaceSettings', true, true, false, false],
  ['billing', true, false, false, false],
  ['deleteWorkspace', true, false, false, false],
];

export function SettingsPage() {
  const { sec } = useParams();
  if (!sec) return <Navigate to="/settings/appearance" replace />;
  if (!VALID.has(sec)) return <NotFoundState />;
  return <SettingsLayout sec={sec as Sec} />;
}

function SettingsLayout({ sec }: { sec: Sec }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  return (
    <div className="flex min-h-0 flex-1" data-settings="">
      <nav className="w-56 shrink-0 border-r border-border px-2 py-4" aria-label={t('settings.navLabel')} data-settings-nav="">
        {SET_NAV.map(g => (
          <div key={g.section} className="mb-3">
            <div className="px-2.5 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground uppercase">{t(`settings.sections.${g.section}`)}</div>
            {g.items.map(it => {
              const Icon = it.icon;
              const on = sec === it.id;
              return (
                <button
                  key={it.id}
                  type="button"
                  data-settings-item={it.id}
                  className={cn(
                    'flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px]',
                    on ? 'bg-accent font-medium text-foreground' : 'text-muted-foreground hover:bg-accent/60 hover:text-foreground',
                  )}
                  onClick={() => void navigate(`/settings/${it.id}`)}
                >
                  <Icon size={15} className="size-[15px] shrink-0" />
                  <span className="truncate">{t(`settings.items.${it.id}`)}</span>
                </button>
              );
            })}
          </div>
        ))}
      </nav>
      <div className="min-w-0 flex-1 overflow-y-auto px-8 py-7" data-settings-body={sec}>
        <SettingsBody sec={sec} />
      </div>
    </div>
  );
}

function Heading({ title, desc }: { title: string; desc: string }) {
  return (
    <div className="mb-6">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-1 text-sm text-muted-foreground">{desc}</p>
    </div>
  );
}

function Srow({ title, desc, children }: { title: string; desc?: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border py-4 last:border-0">
      <div className="min-w-0 max-w-md">
        <div className="text-[13.5px] font-medium">{title}</div>
        {desc ? <div className="mt-0.5 text-[12.5px] text-muted-foreground">{desc}</div> : null}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/** 已存偏好快照（方向 B：各分区用 key 重挂载重置草稿，避免 effect 内 setState）。 */
function useSavedPrefs(): { saved: PrefsData; update: ReturnType<typeof useUpdatePreferences> } {
  const prefs = usePreferences() as PrefsData;
  const update = useUpdatePreferences();
  const saved = useMemo(() => mergePrefs(prefs), [prefs]);
  return { saved, update };
}

function SettingsBody({ sec }: { sec: Sec }) {
  switch (sec) {
    case 'appearance':
      return <AppearanceSec />;
    case 'language':
      return <LanguageSec />;
    case 'datetime':
      return <DatetimeSec />;
    case 'profile':
      return <ProfileSec />;
    case 'preferences':
      return <PreferencesSec />;
    case 'shortcuts':
      return <ShortcutsSec />;
    case 'password':
      return <PasswordSec />;
    case 'workspace':
      return <WorkspaceSec />;
    case 'assist':
      return <AssistSec />;
    case 'members':
      return <LinkSec kind="members" />;
    case 'teams':
      return <LinkSec kind="teams" />;
    case 'projects':
      return <ArchivedProjectsSec />;
    case 'permissions':
      return <PermissionsSec />;
  }
}

function PrefSaveBar({ dirty, pending, onSave, disabled }: { dirty: boolean; pending: boolean; onSave: () => void; disabled?: boolean }) {
  const { t } = useTranslation();
  return (
    <div className="mt-6 flex items-center gap-3">
      <Button type="button" data-pref-save="" disabled={!dirty || pending || !!disabled} onClick={onSave}>
        {t('settings.save')}
      </Button>
      {dirty ? <span className="text-[12.5px] text-muted-foreground">{t('settings.unsaved')}</span> : null}
    </div>
  );
}

function AppearanceSec() {
  const { saved, update } = useSavedPrefs();
  const key = [saved.theme, saved.accent, saved.density, saved.side, saved.motion].join('|');
  return <AppearanceForm key={key} saved={saved} update={update} />;
}

function AppearanceForm({ saved, update }: { saved: PrefsData; update: ReturnType<typeof useUpdatePreferences> }) {
  const { t } = useTranslation();
  const [theme, setTheme] = useState((saved.theme ?? 'system') as ThemePref);
  const [accent, setAccent] = useState((saved.accent ?? 'indigo') as AccentPref);
  const [density, setDensity] = useState((saved.density ?? 'comfortable') as DensityPref);
  const [side, setSide] = useState((saved.side ?? 'comfortable') as DensityPref);
  const [motion, setMotion] = useState((saved.motion ?? 'system') as MotionPref);
  const draft = useMemo(() => ({ ...saved, theme, accent, density, side, motion }), [saved, theme, accent, density, side, motion]);

  useEffect(() => {
    applyPrefsToDom(mergePrefs(draft));
    return () => applyPrefsToDom(mergePrefs(saved));
  }, [draft, saved]);

  const dirty =
    theme !== (saved.theme ?? 'system') ||
    accent !== (saved.accent ?? 'indigo') ||
    density !== (saved.density ?? 'comfortable') ||
    side !== (saved.side ?? 'comfortable') ||
    motion !== (saved.motion ?? 'system');

  return (
    <div>
      <Heading title={t('settings.appearance.heading')} desc={t('settings.appearance.desc')} />
      <div className="mb-2 text-[13px] font-medium">{t('settings.appearance.theme')}</div>
      <p className="mb-3 text-[12.5px] text-muted-foreground">{t('settings.appearance.themeDesc')}</p>
      <div className="mb-6 grid max-w-xl grid-cols-3 gap-2" role="radiogroup" aria-label={t('settings.appearance.theme')} data-theme-cards="">
        {THEME_OPTS.map(({ id: k, icon: Icon, label }) => (
          <button
            key={k}
            type="button"
            role="radio"
            aria-checked={theme === k}
            data-theme={k}
            className={cn(
              'flex flex-col items-start gap-2 rounded-lg border p-3 text-left text-[13px]',
              theme === k ? 'border-[var(--accent)] ring-1 ring-[var(--accent)]' : 'border-border hover:bg-accent/40',
            )}
            onClick={() => setTheme(k)}
          >
            <Icon size={16} />
            <span className="font-medium">{t(label)}</span>
            {theme === k ? <Check size={14} className="text-[var(--accent)]" /> : null}
          </button>
        ))}
      </div>

      <Srow title={t('settings.appearance.accent')} desc={t('settings.appearance.accentDesc')}>
        <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={t('settings.appearance.accent')} data-accent-swatches="">
          {ACCENTS.map(a => (
            <button
              key={a.id}
              type="button"
              role="radio"
              aria-checked={accent === a.id}
              data-accent={a.id}
              aria-label={a.id}
              className={cn('size-7 rounded-full border-2', accent === a.id ? 'border-foreground' : 'border-transparent')}
              style={{ background: a.color }}
              onClick={() => setAccent(a.id)}
            />
          ))}
        </div>
      </Srow>
      <Srow title={t('settings.appearance.density')} desc={t('settings.appearance.densityDesc')}>
        <Seg
          value={density}
          options={[
            ['comfortable', t('settings.appearance.comfortable')],
            ['compact', t('settings.appearance.compact')],
          ]}
          onChange={v => setDensity(v as DensityPref)}
          dataAttr="density"
        />
      </Srow>
      <Srow title={t('settings.appearance.side')} desc={t('settings.appearance.sideDesc')}>
        <Seg
          value={side}
          options={[
            ['comfortable', t('settings.appearance.comfortable')],
            ['compact', t('settings.appearance.compact')],
          ]}
          onChange={v => setSide(v as DensityPref)}
          dataAttr="side"
        />
      </Srow>
      <Srow title={t('settings.appearance.motion')} desc={t('settings.appearance.motionDesc')}>
        <Seg
          value={motion}
          options={[
            ['system', t('settings.appearance.motionSystem')],
            ['reduce', t('settings.appearance.motionReduce')],
          ]}
          onChange={v => setMotion(v as MotionPref)}
          dataAttr="motion"
        />
      </Srow>
      <PrefSaveBar
        dirty={dirty}
        pending={update.isPending}
        onSave={() => update.mutate({ ...saved, theme, accent, density, side, motion }, { onSuccess: () => toast.success(t('settings.saved')) })}
      />
    </div>
  );
}

function Seg({ value, options, onChange, dataAttr }: { value: string; options: [string, string][]; onChange: (v: string) => void; dataAttr: string }) {
  return (
    <div className="inline-flex rounded-md border border-border p-0.5" data-seg={dataAttr}>
      {options.map(([v, label]) => (
        <button
          key={v}
          type="button"
          data-seg-opt={v}
          className={cn('rounded px-2.5 py-1 text-[12.5px]', value === v ? 'bg-accent font-medium' : 'text-muted-foreground hover:text-foreground')}
          onClick={() => onChange(v)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function LanguageSec() {
  const { saved, update } = useSavedPrefs();
  const savedLng = (saved.lang === 'en' || String(saved.lang ?? '').startsWith('English') ? 'en' : 'zh') as 'zh' | 'en';
  return <LanguageForm key={savedLng} saved={saved} savedLng={savedLng} update={update} />;
}

function LanguageForm({ saved, savedLng, update }: { saved: PrefsData; savedLng: 'zh' | 'en'; update: ReturnType<typeof useUpdatePreferences> }) {
  const { t, i18n } = useTranslation();
  const [lng, setLng] = useState<'zh' | 'en'>(savedLng);
  const dirty = lng !== savedLng;
  return (
    <div>
      <Heading title={t('settings.language.heading')} desc={t('settings.language.desc')} />
      <Srow title={t('settings.language.label')}>
        <Select value={lng} onValueChange={v => setLng(v === 'en' ? 'en' : 'zh')}>
          <SelectTrigger className="w-48" data-lang-select="">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="zh">{t('settings.language.zh')}</SelectItem>
            <SelectItem value="en">{t('settings.language.en')}</SelectItem>
          </SelectContent>
        </Select>
      </Srow>
      <span className="sr-only" data-pref-lang={saved.lang ?? ''} />
      <PrefSaveBar
        dirty={dirty}
        pending={update.isPending}
        onSave={() =>
          update.mutate(
            { ...saved, lang: lng },
            {
              onSuccess: () => {
                void i18n.changeLanguage(lng);
                toast.success(t('settings.saved'));
              },
            },
          )
        }
      />
    </div>
  );
}

function TimezonePicker({ value, unrecognized, onChange }: { value: string; unrecognized: boolean; onChange: (id: string) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const zones = useMemo(() => listTimeZones(), []);
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return zones;
    return zones.filter(z => z.toLowerCase().includes(needle));
  }, [zones, q]);
  const label = value || (unrecognized ? t('settings.datetime.tzReselect') : t('settings.datetime.tzPlaceholder'));
  return (
    <Popover
      open={open}
      onOpenChange={o => {
        setOpen(o);
        if (!o) setQ('');
      }}
    >
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          className="w-72 justify-between font-normal"
          data-pref="tz"
          data-tz-unrecognized={unrecognized ? '1' : '0'}
          aria-label={t('settings.datetime.tz')}
        >
          <span className="truncate">{label}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 p-1" align="end" data-tz-pop="">
        <Command shouldFilter={false}>
          <CommandInput
            placeholder={t('settings.datetime.tzSearch')}
            aria-label={t('settings.datetime.tzSearch')}
            value={q}
            onValueChange={setQ}
            data-tz-search=""
          />
          <CommandList>
            <CommandEmpty>{t('settings.datetime.tzEmpty')}</CommandEmpty>
            {filtered.map(z => (
              <CommandItem
                key={z}
                value={z}
                data-tz-option={z}
                onSelect={() => {
                  onChange(z);
                  setOpen(false);
                  setQ('');
                }}
              >
                <span className="truncate">{z}</span>
                {z === value ? <Check className="ml-auto size-4" /> : null}
              </CommandItem>
            ))}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}

function DatetimeSec() {
  const { saved, update } = useSavedPrefs();
  const initial = timezoneControlValue(saved.tz);
  const key = [String(saved.tz ?? ''), saved.dateFmt, saved.weekStart, saved.timeFmt].join('|');
  return <DatetimeForm key={key} saved={saved} update={update} initial={initial} />;
}

function DatetimeForm({
  saved,
  update,
  initial,
}: {
  saved: PrefsData;
  update: ReturnType<typeof useUpdatePreferences>;
  initial: { value: string; unrecognized: boolean };
}) {
  const { t } = useTranslation();
  const [tz, setTz] = useState(initial.value);
  const [unrecognized, setUnrecognized] = useState(initial.unrecognized);
  const [dateFmt, setDateFmt] = useState(saved.dateFmt ?? 'MMM d');
  const [weekStart, setWeekStart] = useState(Number(saved.weekStart ?? 1));
  const [timeFmt, setTimeFmt] = useState<'12' | '24'>(saved.timeFmt === '24' ? '24' : '12');

  const rawTz = String(saved.tz ?? '').trim();
  const savedTz = initial.value;
  const needsTzMigrate = !initial.unrecognized && !!savedTz && rawTz !== savedTz;
  const dirty =
    tz !== savedTz ||
    unrecognized ||
    needsTzMigrate ||
    dateFmt !== (saved.dateFmt ?? 'MMM d') ||
    weekStart !== Number(saved.weekStart ?? 1) ||
    timeFmt !== (saved.timeFmt === '24' ? '24' : '12');

  const canSave = !!tz && !unrecognized;

  return (
    <div>
      <Heading title={t('settings.datetime.heading')} desc={t('settings.datetime.desc')} />
      <Srow title={t('settings.datetime.tz')} desc={unrecognized ? t('settings.datetime.tzUnrecognized') : undefined}>
        <TimezonePicker
          value={tz}
          unrecognized={unrecognized}
          onChange={id => {
            setTz(id);
            setUnrecognized(false);
          }}
        />
      </Srow>
      <Srow title={t('settings.datetime.dateFmt')}>
        <Select value={dateFmt} onValueChange={setDateFmt}>
          <SelectTrigger className="w-40" data-pref="dateFmt">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {DATE_FMTS.map(f => (
              <SelectItem key={f} value={f}>
                {f}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Srow>
      <Srow title={t('settings.datetime.weekStart')}>
        <Select value={String(weekStart)} onValueChange={v => setWeekStart(Number(v))}>
          <SelectTrigger className="w-40" data-pref="weekStart">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="1">{t('settings.datetime.monday')}</SelectItem>
            <SelectItem value="0">{t('settings.datetime.sunday')}</SelectItem>
            <SelectItem value="6">{t('settings.datetime.saturday')}</SelectItem>
          </SelectContent>
        </Select>
      </Srow>
      <Srow title={t('settings.datetime.timeFmt')}>
        <Seg
          value={timeFmt}
          options={[
            ['12', t('settings.datetime.h12')],
            ['24', t('settings.datetime.h24')],
          ]}
          onChange={v => setTimeFmt(v as '12' | '24')}
          dataAttr="timeFmt"
        />
      </Srow>
      <PrefSaveBar
        dirty={dirty}
        pending={update.isPending}
        disabled={!canSave}
        onSave={() =>
          update.mutate(
            { ...saved, tz, dateFmt, weekStart, timeFmt },
            {
              onSuccess: () => toast.success(t('settings.saved')),
              onError: () => {
                setTz(initial.value);
                setUnrecognized(initial.unrecognized);
                setDateFmt(saved.dateFmt ?? 'MMM d');
                setWeekStart(Number(saved.weekStart ?? 1));
                setTimeFmt(saved.timeFmt === '24' ? '24' : '12');
              },
            },
          )
        }
      />
    </div>
  );
}

function ProfileSec() {
  const meId = useMeId();
  const members = useMembers();
  const me = members.find(m => m.id === meId);
  if (!me) return null;
  return <ProfileForm key={me.id} me={me} />;
}

function ProfileForm({ me }: { me: NonNullable<ReturnType<typeof useMembers>[number]> }) {
  const { t } = useTranslation();
  const update = useUpdateMember();
  const [name, setName] = useState(me.name);
  const [title, setTitle] = useState(me.title);
  const [color, setColor] = useState(me.avatar_color);
  return (
    <div>
      <Heading title={t('settings.profile.heading')} desc={t('settings.profile.desc')} />
      <div className="flex max-w-md flex-col gap-4">
        <div className="field space-y-1.5">
          <Label htmlFor="set-name">{t('settings.profile.name')}</Label>
          <Input id="set-name" value={name} data-profile="name" onChange={e => setName(e.target.value)} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="set-title">{t('settings.profile.title')}</Label>
          <Input id="set-title" value={title} data-profile="title" onChange={e => setTitle(e.target.value)} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="set-email">{t('settings.profile.email')}</Label>
          <Input id="set-email" value={me.email} readOnly disabled data-profile="email" />
          <p className="text-[12px] text-muted-foreground">{t('settings.profile.emailHint')}</p>
        </div>
        <div className="space-y-1.5">
          <Label>{t('settings.profile.avatarColor')}</Label>
          <div className="flex gap-1.5" data-profile="avatarColor">
            {AVATAR_COLORS.map(c => (
              <button
                key={c}
                type="button"
                aria-label={c}
                data-avatar-color={c}
                className={cn('size-7 rounded-full border-2', color === c ? 'border-foreground' : 'border-transparent')}
                style={{ background: c }}
                onClick={() => setColor(c)}
              />
            ))}
          </div>
        </div>
        <div>
          <Button
            data-profile-save=""
            disabled={update.isPending}
            onClick={() =>
              update.mutate(
                { id: me.id, patch: { name: name.trim() || me.name, title, avatar_color: color } },
                { onSuccess: () => toast.success(t('settings.profile.saved')) },
              )
            }
          >
            {t('settings.profile.save')}
          </Button>
        </div>
      </div>
    </div>
  );
}

function PreferencesSec() {
  const { saved, update } = useSavedPrefs();
  const key = [saved.home, saved.openTasks, String(saved.confirmDelete)].join('|');
  return <PreferencesForm key={key} saved={saved} update={update} />;
}

function PreferencesForm({ saved, update }: { saved: PrefsData; update: ReturnType<typeof useUpdatePreferences> }) {
  const { t } = useTranslation();
  const [home, setHome] = useState(saved.home ?? 'home');
  const [openTasks, setOpenTasks] = useState<'drawer' | 'page'>((saved.openTasks as 'drawer' | 'page') ?? 'drawer');
  const [confirmDelete, setConfirmDelete] = useState(saved.confirmDelete !== false);
  const dirty = home !== (saved.home ?? 'home') || openTasks !== ((saved.openTasks as string) ?? 'drawer') || confirmDelete !== (saved.confirmDelete !== false);
  return (
    <div>
      <Heading title={t('settings.preferences.heading')} desc={t('settings.preferences.desc')} />
      <Srow title={t('settings.preferences.home')} desc={t('settings.preferences.homeDesc')}>
        <Select value={home} onValueChange={setHome}>
          <SelectTrigger className="w-44" data-pref="home">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="home">{t('settings.preferences.homeHome')}</SelectItem>
            <SelectItem value="mytasks">{t('settings.preferences.homeMyTasks')}</SelectItem>
            <SelectItem value="inbox">{t('settings.preferences.homeInbox')}</SelectItem>
          </SelectContent>
        </Select>
      </Srow>
      <Srow title={t('settings.preferences.openTasks')} desc={t('settings.preferences.openTasksDesc')}>
        <Seg
          value={openTasks}
          options={[
            ['drawer', t('settings.preferences.openDrawer')],
            ['page', t('settings.preferences.openPage')],
          ]}
          onChange={v => setOpenTasks(v as 'drawer' | 'page')}
          dataAttr="openTasks"
        />
      </Srow>
      <Srow title={t('settings.preferences.confirmDelete')}>
        <Toggle pressed={confirmDelete} data-pref="confirmDelete" onPressedChange={setConfirmDelete} aria-label={t('settings.preferences.confirmDelete')}>
          {confirmDelete ? <Check size={14} /> : <Minus size={14} />}
        </Toggle>
      </Srow>
      <PrefSaveBar
        dirty={dirty}
        pending={update.isPending}
        onSave={() => update.mutate({ ...saved, home, openTasks, confirmDelete }, { onSuccess: () => toast.success(t('settings.saved')) })}
      />
    </div>
  );
}

function ShortcutsSec() {
  const { t } = useTranslation();
  const { open } = useShortcutsDialog();
  return (
    <div>
      <Heading title={t('settings.shortcuts.heading')} desc={t('settings.shortcuts.desc')} />
      <Button type="button" variant="secondary" data-open-shortcuts="" onClick={open}>
        {t('settings.shortcuts.openDialog')}
      </Button>
    </div>
  );
}

function PasswordSec() {
  const { t } = useTranslation();
  const change = useChangePassword();
  const [oldP, setOldP] = useState('');
  const [neu, setNeu] = useState('');
  const [confirm, setConfirm] = useState('');
  return (
    <div>
      <Heading title={t('settings.password.heading')} desc={t('settings.password.desc')} />
      <form
        className="flex max-w-md flex-col gap-4"
        data-password-form=""
        onSubmit={e => {
          e.preventDefault();
          if (neu !== confirm) {
            toast.error(t('settings.password.mismatch'));
            return;
          }
          change.mutate(
            { old_password: oldP, new_password: neu },
            {
              onSuccess: () => {
                toast(t('settings.password.success'));
                setOldP('');
                setNeu('');
                setConfirm('');
              },
            },
          );
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="pw-old">{t('settings.password.old')}</Label>
          <Input id="pw-old" type="password" autoComplete="current-password" value={oldP} data-pw="old" onChange={e => setOldP(e.target.value)} required />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="pw-new">{t('settings.password.new')}</Label>
          <Input
            id="pw-new"
            type="password"
            autoComplete="new-password"
            value={neu}
            data-pw="new"
            onChange={e => setNeu(e.target.value)}
            required
            minLength={10}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="pw-confirm">{t('settings.password.confirm')}</Label>
          <Input
            id="pw-confirm"
            type="password"
            autoComplete="new-password"
            value={confirm}
            data-pw="confirm"
            onChange={e => setConfirm(e.target.value)}
            required
            minLength={10}
          />
        </div>
        <Button type="submit" disabled={change.isPending} data-pw-submit="">
          {t('settings.password.submit')}
        </Button>
      </form>
    </div>
  );
}

function WorkspaceSec() {
  const prefs = usePreferences() as PrefsData;
  const saved = mergePrefs(prefs);
  const ws = (saved.workspace ?? { name: 'Memo', url: 'memo' }) as WorkspacePref;
  return <WorkspaceForm key={`${ws.name}\0${ws.url}`} ws={ws} saved={saved} />;
}

function WorkspaceForm({ ws, saved }: { ws: WorkspacePref; saved: PrefsData }) {
  const { t } = useTranslation();
  const update = useUpdatePreferences();
  const [name, setName] = useState(ws.name);
  const [url, setUrl] = useState(ws.url);
  return (
    <div>
      <Heading title={t('settings.workspace.heading')} desc={t('settings.workspace.desc')} />
      <div className="flex max-w-md flex-col gap-4" data-workspace-form="">
        <div className="space-y-1.5">
          <Label htmlFor="ws-name">{t('settings.workspace.name')}</Label>
          <Input id="ws-name" value={name} data-ws="name" onChange={e => setName(e.target.value)} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="ws-url">{t('settings.workspace.url')}</Label>
          <div className="flex">
            <span className="inline-flex items-center rounded-l-md border border-r-0 border-border bg-muted px-2.5 text-[12.5px] text-muted-foreground">
              {t('settings.workspace.urlPrefix')}
            </span>
            <Input id="ws-url" className="rounded-l-none" value={url} data-ws="url" onChange={e => setUrl(e.target.value)} />
          </div>
        </div>
        <Button
          data-ws-save=""
          disabled={update.isPending}
          onClick={() => {
            update.mutate(
              { ...saved, workspace: { ...ws, name: name.trim() || ws.name, url: url.trim() || ws.url } },
              { onSuccess: () => toast.success(t('settings.workspace.saved')) },
            );
          }}
        >
          {t('settings.workspace.save')}
        </Button>
      </div>
    </div>
  );
}

function LinkSec({ kind }: { kind: 'members' | 'teams' }) {
  const { t } = useTranslation();
  const to = kind === 'members' ? '/members' : '/members?tab=teams';
  const title = t(`settings.items.${kind}`);
  return (
    <div>
      <Heading title={title} desc={t(`settings.workspace.${kind}Link`)} />
      <Button asChild variant="secondary" data-settings-link={kind}>
        <Link to={to}>{t(`settings.workspace.${kind}Link`)}</Link>
      </Button>
    </div>
  );
}

function ArchivedProjectsSec() {
  const { t } = useTranslation();
  // 只列我可见的已归档项目；恢复 / 删除见 project-lifecycle（PR-15a，R7）
  const projects = useVisibleProjects().filter(p => p.archived);
  const { restore, remove } = useProjectLifecycle();
  return (
    <div>
      <Heading title={t('settings.items.projects')} desc={t('settings.workspace.projectsDesc')} />
      {projects.length === 0 ? (
        <p className="text-sm text-muted-foreground" data-archive-empty="">
          {t('settings.workspace.archiveEmpty')}
        </p>
      ) : (
        <ul className="max-w-lg divide-y divide-border rounded-lg border border-border" data-archived-list="">
          {projects.map(p => (
            <li key={p.id} className="flex items-center gap-2 px-3 py-2.5 text-[13px]">
              <ProjectIcon project={p} size="sm" />
              <span className="flex-1 truncate">{p.name}</span>
              <Button size="sm" variant="secondary" onClick={() => restore(p)} data-restore-project={p.id}>
                {t('write.projectLife.restore')}
              </Button>
              <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => remove(p)} data-delete-project={p.id}>
                {t('write.projectLife.delete')}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function PermissionsSec() {
  const { t } = useTranslation();
  return (
    <div>
      <Heading title={t('settings.items.permissions')} desc={t('settings.workspace.permissionsDesc')} />
      <div className="overflow-x-auto rounded-xl border border-border bg-card" data-settings-perms="">
        <table className="w-full min-w-[560px] text-[13px]">
          <thead>
            <tr className="border-b border-border text-left text-muted-foreground">
              <th className="px-3.5 py-2.5 font-medium">{t('members.permission')}</th>
              {ROLES.map(r => (
                <th key={r} className="px-3 py-2.5 text-center font-medium">
                  {t(`domain.role.${r as Role}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {PERMS.map(([key, ...flags]) => (
              <tr key={key} className="border-b border-border/70 last:border-0">
                <td className="px-3.5 py-2.5">{t(`members.perms.${key}`)}</td>
                {flags.map((ok, i) => (
                  <td key={ROLES[i]} className="px-3 py-2.5 text-center">
                    {ok ? (
                      <Check className="mx-auto size-4 text-[var(--green)]" aria-label={t('members.allowed')} />
                    ) : (
                      <Minus className="mx-auto size-4 text-muted-foreground" aria-label={t('members.notAllowed')} />
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function AssistSec() {
  const { t } = useTranslation();
  const [endpoint, setEndpoint] = useState('');
  const [modelId, setModelId] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [masked, setMasked] = useState<string | null>(null);
  const [configured, setConfigured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    import('@/lib/assist')
      .then(({ getAssistModel }) => getAssistModel())
      .then(cfg => {
        if (cancelled) return;
        setConfigured(cfg.configured);
        setEndpoint(cfg.endpoint_url || '');
        setModelId(cfg.model_id || '');
        setMasked(cfg.api_key_masked || null);
      })
      .catch(e => {
        if (!cancelled) toast.error(String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const save = () => {
    setSaving(true);
    import('@/lib/assist')
      .then(({ putAssistModel }) =>
        putAssistModel({
          endpoint_url: endpoint.trim(),
          model_id: modelId.trim(),
          api_key: apiKey.trim() ? apiKey.trim() : undefined,
        }),
      )
      .then(cfg => {
        setConfigured(cfg.configured);
        setEndpoint(cfg.endpoint_url || '');
        setModelId(cfg.model_id || '');
        setMasked(cfg.api_key_masked || null);
        setApiKey('');
        toast.success(t('settings.assist.saved'));
      })
      .catch(e => toast.error(e instanceof ApiError && e.detail ? e.detail : e instanceof Error ? e.message : String(e)))
      .finally(() => setSaving(false));
  };

  return (
    <div data-settings-assist="">
      <Heading title={t('settings.assist.heading')} desc={t('settings.assist.desc')} />
      {loading ? (
        <p className="text-sm text-muted-foreground">…</p>
      ) : (
        <>
          <p className="mb-4 text-sm text-muted-foreground">
            {configured ? t('settings.assist.configured') : t('settings.assist.notConfigured')}
            {masked ? ` · ${t('settings.assist.apiKeyMasked')}: ${masked}` : ''}
          </p>
          <div className="flex max-w-lg flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="assist-endpoint">{t('settings.assist.endpoint')}</Label>
              <Input id="assist-endpoint" value={endpoint} onChange={e => setEndpoint(e.target.value)} placeholder={t('settings.assist.endpointPlaceholder')} />
              <p className="text-[12px] text-muted-foreground">{t('settings.assist.endpointHint')}</p>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="assist-model">{t('settings.assist.modelId')}</Label>
              <Input id="assist-model" value={modelId} onChange={e => setModelId(e.target.value)} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="assist-key">{t('settings.assist.apiKey')}</Label>
              <Input
                id="assist-key"
                type="password"
                autoComplete="off"
                value={apiKey}
                onChange={e => setApiKey(e.target.value)}
                placeholder={configured ? '••••' : ''}
              />
              <p className="text-[12px] text-muted-foreground">{t('settings.assist.apiKeyHint')}</p>
            </div>
            <Button type="button" disabled={saving || !endpoint.trim() || !modelId.trim()} onClick={save}>
              {t('settings.assist.save')}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
