import { Loader2, Sparkles, Stethoscope } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ApiError } from '@/lib/api/client';
import { postDiagnose, postNormalize, type NormalizeSuggestion } from '@/lib/assist';
import { errorMessage } from '@/lib/query/mutations';

/** 表单内「规范化」：请求建议并预填，确认写入仍由原表单提交完成（IA-AC2）。 */
export function NormalizeButton({
  entityType,
  getFields,
  apply,
}: {
  entityType: 'project' | 'task';
  getFields: () => {
    name?: string;
    title?: string;
    desc?: string;
    status?: string;
    priority?: string;
    due?: string | null;
  };
  apply: (suggestion: NormalizeSuggestion) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const onClick = () => {
    setBusy(true);
    const fields = getFields();
    postNormalize({ entity_type: entityType, ...fields })
      .then(res => {
        apply(res.suggestion);
        toast.success(res.suggestion.summary || t('assist.normalizeApplied'));
      })
      .catch(e => {
        if (e instanceof ApiError && e.status === 401) return;
        toast.error(errorMessage(e));
      })
      .finally(() => setBusy(false));
  };
  return (
    <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={onClick} data-assist="normalize">
      {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
      {t('assist.normalize')}
    </Button>
  );
}

/** 工作台/项目页诊断入口：只读展示，不写库（IA-AC3）。 */
export function DiagnoseButton({
  scope,
  projectId,
  taskId,
  label,
}: {
  scope: 'project' | 'task' | 'workbench';
  projectId?: string;
  taskId?: string;
  label?: string;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [text, setText] = useState('');
  const [facts, setFacts] = useState<string[]>([]);
  const onClick = () => {
    setBusy(true);
    postDiagnose({
      scope,
      project_id: projectId,
      task_id: taskId,
    })
      .then(res => {
        setText(res.diagnosis);
        setFacts(res.facts || []);
        setOpen(true);
      })
      .catch(e => {
        if (e instanceof ApiError && e.status === 401) return;
        toast.error(errorMessage(e));
      })
      .finally(() => setBusy(false));
  };
  return (
    <>
      <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={onClick} data-assist="diagnose">
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Stethoscope className="size-3.5" />}
        {label ?? t('assist.diagnose')}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-[560px]" data-dialog="assist-diagnose">
          <DialogHeader>
            <DialogTitle>{t('assist.diagnoseTitle')}</DialogTitle>
            <DialogDescription>{t('assist.diagnoseHint')}</DialogDescription>
          </DialogHeader>
          <div className="max-h-[50vh] space-y-3 overflow-y-auto whitespace-pre-wrap text-sm leading-relaxed">{text}</div>
          {facts.length > 0 && (
            <details className="text-xs text-muted-foreground">
              <summary>{t('assist.facts')}</summary>
              <ul className="mt-2 list-disc space-y-1 pl-4">
                {facts.map(f => (
                  <li key={f}>{f}</li>
                ))}
              </ul>
            </details>
          )}
          <DialogFooter>
            <Button type="button" onClick={() => setOpen(false)}>
              {t('assist.close')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

export function AssistToolbar({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2" data-assist-toolbar="">
      {children}
    </div>
  );
}

/** 任务抽屉：先展示建议，确认后再经既有 PATCH 写入（IA-AC2）。 */
export function DrawerTaskNormalize({
  getFields,
  onConfirm,
}: {
  getFields: () => {
    title?: string;
    desc?: string;
    status?: string;
    priority?: string;
    due?: string | null;
  };
  onConfirm: (suggestion: NormalizeSuggestion) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [suggestion, setSuggestion] = useState<NormalizeSuggestion | null>(null);
  const request = () => {
    setBusy(true);
    postNormalize({ entity_type: 'task', ...getFields() })
      .then(res => {
        setSuggestion(res.suggestion);
        setOpen(true);
      })
      .catch(e => {
        if (e instanceof ApiError && e.status === 401) return;
        toast.error(errorMessage(e));
      })
      .finally(() => setBusy(false));
  };
  const confirm = () => {
    if (!suggestion) return;
    onConfirm(suggestion);
    setOpen(false);
    toast.success(t('assist.normalizeApplied'));
  };
  return (
    <>
      <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={request} data-assist="normalize">
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
        {t('assist.normalize')}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-[520px]" data-dialog="assist-normalize-confirm">
          <DialogHeader>
            <DialogTitle>{t('assist.normalize')}</DialogTitle>
            <DialogDescription>{suggestion?.summary || t('assist.normalizeApplied')}</DialogDescription>
          </DialogHeader>
          {suggestion && (
            <div className="space-y-2 text-sm">
              {suggestion.title ? (
                <div>
                  <div className="text-muted-foreground">{t('write.newTask.name')}</div>
                  <div className="font-medium">{suggestion.title}</div>
                </div>
              ) : null}
              {suggestion.desc ? (
                <div>
                  <div className="text-muted-foreground">{t('write.newTask.desc')}</div>
                  <div className="whitespace-pre-wrap">{suggestion.desc}</div>
                </div>
              ) : null}
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setOpen(false)}>
              {t('write.cancel')}
            </Button>
            <Button type="button" onClick={confirm} data-assist="normalize-confirm">
              {t('assist.apply')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
