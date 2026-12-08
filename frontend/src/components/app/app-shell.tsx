import {
  Activity,
  Bell,
  Building2,
  CalendarDays,
  ChartGantt,
  ChevronDown,
  CircleCheck,
  FolderKanban,
  FolderPlus,
  House,
  Inbox,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Plus,
  Search,
  Settings,
  Star,
  UserPlus,
  Users,
  UsersRound,
} from 'lucide-react';
import { type CSSProperties, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, NavLink, Outlet, useLocation, useMatch } from 'react-router';
import { CreateDialogsProvider, useCreateDialogs } from '@/components/app/create-dialogs';
import { EventDialogsProvider } from '@/components/app/event-dialogs';
import { ProjectLifecycleProvider } from '@/components/app/project-lifecycle';
import { ProjectShareEditProvider } from '@/components/app/project-share-edit';
import { SavedViewDialogsProvider } from '@/components/app/saved-view-dialogs';
import { PrefsApplier } from '@/components/app/prefs-applier';
import { KeyboardProvider } from '@/components/app/keyboard';
import { ShortcutsDialogProvider } from '@/components/app/shortcuts-dialog';
import { SidebarProjectList } from '@/components/app/sidebar-project';
import { Button } from '@/components/ui/button';
import { FailedState } from '@/components/app/error-states';
import { MemberAvatar, ProjectIcon } from '@/components/app/domain-ui';
import { TaskDrawer } from '@/components/app/task-drawer';
import { Breadcrumb, BreadcrumbItem, BreadcrumbLink, BreadcrumbList, BreadcrumbPage, BreadcrumbSeparator } from '@/components/ui/breadcrumb';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
} from '@/components/ui/sidebar';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Skeleton } from '@/components/ui/skeleton';
import { Toaster } from '@/components/ui/sonner';
import { TooltipProvider } from '@/components/ui/tooltip';
import { daysFromToday } from '@/lib/domain/dates';
import { canSee } from '@/lib/domain/tasks';
import { useLogout, useMe, useSwitchTenant, useTenants } from '@/lib/query/auth';
import { useMeId, useMembers, useNotifs, usePreferences, useProjects, useSnapshotLoader } from '@/lib/query/entities';
import { useIsHiddenProject, useListedProjects, useVisibleTasks } from '@/lib/query/visibility';

/**
 * 应用外壳（R1「应用外壳按 4_1-home.svg」；映射表「外壳 / 侧栏导航 / 工作区头 / 顶栏面包屑」行）。
 * PR-10b 放出：收件箱 / 搜索 / 成员 / 动态 / 铃铛到 inbox / 命令面板与快捷键；设置/外观/主题仍属 PR-11。
 * 工作区头不可点（切换工作区属负范围）。/notifications 保持 404。
 */
export function AppShell() {
  const snapshot = useSnapshotLoader();
  return (
    <TooltipProvider>
      <CreateDialogsProvider>
        <EventDialogsProvider>
          <SavedViewDialogsProvider>
            <ProjectLifecycleProvider>
              <ProjectShareEditProvider>
                <ShortcutsDialogProvider>
                  <SidebarProvider>
                    <KeyboardProvider>
                      {snapshot.isSuccess ? <PrefsApplier /> : null}
                      {snapshot.isSuccess ? <AppSidebar /> : <Sidebar />}
                      <SidebarInset>
                        <Topbar ready={snapshot.isSuccess} />
                        <div id="main-content" tabIndex={-1} className="flex-1 outline-none">
                          {snapshot.isSuccess ? (
                            <>
                              <Outlet />
                              <TaskDrawer />
                            </>
                          ) : snapshot.isError ? (
                            <FailedState />
                          ) : (
                            <ContentSkeleton />
                          )}
                        </div>
                      </SidebarInset>
                    </KeyboardProvider>
                  </SidebarProvider>
                </ShortcutsDialogProvider>
              </ProjectShareEditProvider>
            </ProjectLifecycleProvider>
          </SavedViewDialogsProvider>
        </EventDialogsProvider>
      </CreateDialogsProvider>
      {/* 原型 overlays.css .toast：右下 20px、深底（--text）浅字（--text-inv）、默认 4200ms；收藏提示单独 1.8s（Q11） */}
      <Toaster
        position="bottom-right"
        offset={20}
        duration={4200}
        style={
          {
            '--normal-bg': 'var(--text)',
            '--normal-text': 'var(--text-inv)',
            '--normal-border': 'var(--text)',
            pointerEvents: 'auto',
          } as CSSProperties
        }
        toastOptions={{
          classNames: {
            toast: 'pointer-events-auto!',
            actionButton: 'pointer-events-auto! bg-transparent! font-semibold! text-[var(--text-inv)]!',
          },
        }}
      />
    </TooltipProvider>
  );
}

function ContentSkeleton() {
  const { t } = useTranslation();
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-4 p-8" role="status" aria-label={t('states.loading')}>
      <Skeleton className="h-8 w-64" />
      <Skeleton className="h-4 w-96" />
      <div className="grid grid-cols-4 gap-3">
        {[0, 1, 2, 3].map(i => (
          <Skeleton key={i} className="h-24" />
        ))}
      </div>
      <Skeleton className="h-72" />
    </div>
  );
}

function AppSidebar() {
  const { t } = useTranslation();
  const meId = useMeId();
  const members = useMembers();
  const projects = useProjects();
  const tasks = useVisibleTasks();
  const listedProjects = useListedProjects();
  const isHidden = useIsHiddenProject();
  const prefs = usePreferences();
  const logout = useLogout();
  const tenants = useTenants();
  const switchTenant = useSwitchTenant();
  const currentTenantId = useMe().data?.tenant_id;
  const projectMatch = useMatch('/projects/:projectId/*');
  const currentProject = projectMatch?.params.projectId;
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const onHome = useMatch('/') !== null;
  const onMyTasks = useMatch('/my-tasks') !== null;
  const onProjects = useMatch('/projects') !== null;
  const onCalendar = useMatch('/calendar') !== null;
  const onTimeline = useMatch('/timeline') !== null;
  const onFavorites = useMatch('/favorites') !== null;
  const onOverview = useMatch('/overview') !== null;
  const onTasks = useMatch('/tasks') !== null;
  const onInbox = useMatch('/inbox') !== null;
  const onMembersList = useMatch('/members');
  const onMemberDetail = useMatch('/members/:memberId');
  const onMembers = onMembersList !== null || onMemberDetail !== null;
  const onActivity = useMatch('/activity') !== null;
  const onSettingsExact = useMatch('/settings');
  const onSettingsSec = useMatch('/settings/:sec');
  const onSettings = onSettingsExact !== null || onSettingsSec !== null;

  const me = members.find(m => m.id === meId);
  const ws = (prefs as { workspace?: { name?: string } }).workspace;
  const wsName = ws?.name || t('app.brand');
  const visibleIds = new Set(projects.filter(p => canSee(p, meId)).map(p => p.id));
  // 原型 renderSidebar：我的任务计数 = 分配给我、未完成、截止日 ≤ 今天（仅可见项目）
  const myDue = tasks.filter(x => x.assignee_id === meId && x.status !== 'done' && x.due && daysFromToday(x.due) <= 0 && visibleIds.has(x.project_id)).length;
  // 侧栏：可见项目排除归档与已完成、按 order；不可见项目不论 status / archived 都照常列出，排在最后按名称升序
  // （FRIDAY 裁定 #12 17:27 总 AC、17:38 archived、17:39 order 追加 AC；集合与顺序见 useListedProjects）
  const sideProjects = listedProjects.filter(p => isHidden(p) || p.status !== 'complete');

  return (
    <Sidebar>
      <SidebarHeader>
        <div className="flex items-center gap-2 px-2 py-1">
          <span className="grid size-[22px] place-items-center rounded-md bg-foreground text-xs font-semibold text-background">
            {wsName.slice(0, 1).toUpperCase()}
          </span>
          <span className="flex-1 truncate text-sm font-semibold text-foreground">{wsName}</span>
          <SidebarTrigger className="size-7" />
        </div>
      </SidebarHeader>
      {/* 侧栏滚动区（原型 shell/layout.js:98 `.side-scroll`，shell.css:73–82 隐藏滚动条）：`scroll-area` type scroll，仅滚动时显示细滚动条 */}
      <SidebarContent className="overflow-hidden">
        <ScrollArea type="scroll" className="min-h-0 flex-1 [&_[data-slot=scroll-area-viewport]>div]:block!">
          <div className="flex flex-col gap-2">
            <SidebarGroup>
              <SidebarMenu aria-label={t('shell.nav.main')}>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onHome}>
                    <NavLink to="/" end>
                      <House />
                      <span>{t('shell.nav.home')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onMyTasks}>
                    <NavLink to="/my-tasks">
                      <CircleCheck />
                      <span>{t('shell.nav.myTasks')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                  {myDue > 0 && <SidebarMenuBadge>{myDue}</SidebarMenuBadge>}
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onInbox}>
                    <NavLink to="/inbox" data-nav="inbox">
                      <Inbox />
                      <span>{t('shell.nav.inbox')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onFavorites}>
                    <NavLink to="/favorites">
                      <Star />
                      <span>{t('shell.nav.favorites')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarGroup>
            <SidebarGroup>
              <SidebarGroupLabel>{t('shell.nav.workspace')}</SidebarGroupLabel>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onOverview}>
                    <NavLink to="/overview">
                      <LayoutDashboard />
                      <span>{t('shell.nav.overview')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onProjects}>
                    <NavLink to="/projects" end>
                      <FolderKanban />
                      <span>{t('shell.nav.projects')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onTasks}>
                    <NavLink to="/tasks">
                      <ListChecks />
                      <span>{t('shell.nav.tasks')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onCalendar}>
                    <NavLink to="/calendar">
                      <CalendarDays />
                      <span>{t('shell.nav.calendar')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onTimeline}>
                    <NavLink to="/timeline">
                      <ChartGantt />
                      <span>{t('shell.nav.timeline')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onMembers}>
                    <NavLink to="/members" data-nav="members">
                      <Users />
                      <span>{t('shell.nav.members')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onActivity}>
                    <NavLink to="/activity" data-nav="activity">
                      <Activity />
                      <span>{t('shell.nav.activity')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild isActive={onSettings}>
                    <NavLink to="/settings/appearance" data-nav="settings">
                      <Settings />
                      <span>{t('shell.nav.settings')}</span>
                    </NavLink>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarGroup>
            <SidebarGroup>
              <SidebarGroupLabel>{t('shell.nav.projects')}</SidebarGroupLabel>
              <SidebarMenu>
                <SidebarProjectList
                  projects={sideProjects}
                  currentProject={currentProject}
                  currentTab={projectMatch?.params['*']?.split('/')[0] || undefined}
                  expanded={expanded}
                  setExpanded={setExpanded}
                />
              </SidebarMenu>
            </SidebarGroup>
          </div>
        </ScrollArea>
      </SidebarContent>
      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <SidebarMenuButton aria-label={t('shell.account')}>
                  <MemberAvatar member={me} />
                  <span className="truncate font-medium text-foreground">{me?.name}</span>
                </SidebarMenuButton>
              </DropdownMenuTrigger>
              <DropdownMenuContent side="top" align="start" className="w-56">
                {tenants.data && tenants.data.length > 1 && (
                  <>
                    <DropdownMenuLabel>{t('shell.switchTenant')}</DropdownMenuLabel>
                    {tenants.data
                      .filter(tenant => tenant.id !== currentTenantId)
                      .map(tenant => (
                        <DropdownMenuItem key={tenant.id} onSelect={() => switchTenant.mutate(tenant.id)} disabled={switchTenant.isPending}>
                          <Building2 />
                          {tenant.name}
                        </DropdownMenuItem>
                      ))}
                  </>
                )}
                <DropdownMenuItem onSelect={() => logout.mutate()} disabled={logout.isPending}>
                  <LogOut />
                  {t('shell.signOut')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  );
}

function Topbar({ ready }: { ready: boolean }) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  return (
    <header className="sticky top-0 z-10 flex h-12 shrink-0 items-center gap-2 border-b border-border bg-background px-4">
      <SidebarTrigger className="md:hidden" />
      <a href="#main-content" className="sr-only focus:not-sr-only">
        {t('shell.skipToContent')}
      </a>
      <Breadcrumb aria-label={t('shell.breadcrumb')}>
        <BreadcrumbList>{ready && <Crumbs pathname={pathname} />}</BreadcrumbList>
      </Breadcrumb>
      <span className="flex-1" />
      {ready && (
        <>
          <Button variant="ghost" size="icon-sm" asChild aria-label={t('shell.search')} data-topbar-search="">
            <Link to="/search">
              <Search />
            </Link>
          </Button>
          <BellLink />
          <CreateMenu />
        </>
      )}
    </header>
  );
}

/** 顶栏「新建」菜单（PR-10b：任务/项目 + N/P；团队与新建成员）。 */
function CreateMenu() {
  const { t } = useTranslation();
  const { newTask, newProject, newMember, newTeam } = useCreateDialogs();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="secondary" size="sm" aria-label={t('shell.create.label')} data-create-menu="">
          <Plus />
          {t('shell.create.open')}
          <ChevronDown className="size-3" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-[220px]">
        <DropdownMenuLabel>{t('shell.create.heading')}</DropdownMenuLabel>
        <DropdownMenuItem onSelect={() => newTask()} data-create="task">
          <CircleCheck />
          {t('shell.create.task')}
          <DropdownMenuShortcut>N</DropdownMenuShortcut>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => newProject()} data-create="project">
          <FolderPlus />
          {t('shell.create.project')}
          <DropdownMenuShortcut>P</DropdownMenuShortcut>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => newTeam()} data-create="team">
          <UsersRound />
          {t('shell.create.team')}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => newMember()} data-create="member">
          <UserPlus />
          {t('shell.create.member')}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function BellLink() {
  const { t } = useTranslation();
  const notifs = useNotifs();
  const unread = notifs.filter(n => !n.read).length;
  return (
    <Button variant="ghost" size="icon-sm" asChild aria-label={t('shell.bell')} data-topbar-bell="" data-unread={unread}>
      <Link to="/inbox" className="relative">
        <Bell />
        {unread > 0 && <span className="absolute top-1.5 right-1.5 size-1.5 rounded-full bg-destructive" data-unread-dot="" aria-hidden />}
      </Link>
    </Button>
  );
}

function Crumbs({ pathname }: { pathname: string }) {
  const { t } = useTranslation();
  const projects = useProjects();
  const project = useMatch('/projects/:projectId/*');
  if (project) {
    const p = projects.find(x => x.id === project.params.projectId);
    return (
      <>
        <BreadcrumbItem>
          <BreadcrumbLink asChild>
            <Link to="/projects">{t('shell.nav.projects')}</Link>
          </BreadcrumbLink>
        </BreadcrumbItem>
        {p && (
          <>
            <BreadcrumbSeparator />
            <BreadcrumbItem>
              {/* 原型 shell/layout.js:172–177：面包屑项目名前为项目图标（不可见项目同样，17:27 总 AC 允许图标）；
                  点击进入项目「概览」 tab（data-tab="overview"，R21 入口） */}
              <BreadcrumbLink asChild>
                <Link to={`/projects/${p.id}/overview`} className="flex items-center gap-1.5 font-normal text-foreground" data-crumb-project="">
                  <ProjectIcon project={p} size="sm" />
                  {p.name}
                </Link>
              </BreadcrumbLink>
            </BreadcrumbItem>
          </>
        )}
      </>
    );
  }
  const name =
    pathname === '/my-tasks'
      ? t('shell.nav.myTasks')
      : pathname === '/inbox'
        ? t('shell.nav.inbox')
        : pathname === '/favorites'
          ? t('shell.nav.favorites')
          : pathname === '/overview'
            ? t('shell.nav.overview')
            : pathname === '/tasks'
              ? t('shell.nav.tasks')
              : pathname === '/calendar'
                ? t('shell.nav.calendar')
                : pathname === '/timeline'
                  ? t('shell.nav.timeline')
                  : pathname === '/projects'
                    ? t('shell.nav.projects')
                    : pathname === '/members' || pathname.startsWith('/members/')
                      ? t('shell.nav.members')
                      : pathname === '/activity'
                        ? t('shell.nav.activity')
                        : pathname === '/search' || pathname.startsWith('/search')
                          ? t('shell.nav.search')
                          : pathname.startsWith('/teams/')
                            ? t('shell.nav.teams')
                            : pathname === '/'
                              ? t('shell.nav.home')
                              : t('shell.notFound');
  return (
    <BreadcrumbItem>
      <BreadcrumbPage>{name}</BreadcrumbPage>
    </BreadcrumbItem>
  );
}
