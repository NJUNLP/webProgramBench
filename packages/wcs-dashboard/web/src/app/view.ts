import { Injectable, inject } from '@angular/core';
import { I18n } from './i18n';

const STATES = new Set([
  'RUNNING',
  'COMPLETED',
  'FAILED',
  'CRASHED',
  'CANCELLED',
  'CANCELLING',
  'SCHEDULED',
  'PENDING',
  'NOT_STARTED',
  'PAUSED',
  'running',
  'exited',
  'created',
  'restarting',
  'paused',
  'healthy',
  'unhealthy',
  'starting',
  'not_configured',
  'reserved',
  'released',
  'closing',
  'prepared',
  'stopped',
  'partial',
  'missing',
  'unknown',
  'loading',
  'ok',
  'error',
  'conflict',
  'skipped',
  'pending',
]);

export function tone(value: string) {
  return value === 'COMPLETED' ? 'completed'
    : ['FAILED', 'CRASHED', 'unhealthy', 'missing', 'error', 'conflict'].includes(value)
    ? 'bad'
    : ['RUNNING', 'running', 'healthy', 'ok'].includes(value)
      ? 'good'
      : ['SCHEDULED', 'PENDING', 'CANCELLING', 'partial', 'closing', 'starting'].includes(value)
        ? 'warn'
        : 'neutral';
}
export function environment(item: any, actual: any): string {
  if (item.reservation_state === 'released') return 'released';
  if (item.reservation_state === 'closing') return 'closing';
  if (!item.exists) return 'missing';
  if (!actual || actual.exit_code) return 'unknown';
  const containers = (actual.result?.data?.containers || []).filter(
    (c: any) => c.workspace === item.directory && !c.oneoff,
  );
  if (!containers.length) return 'prepared';
  if (containers.some((c: any) => c.health === 'unhealthy')) return 'unhealthy';
  const completed = (c: any) => c.state === 'exited' && c.exit_code === 0 &&
    (item.completion_services || []).some((s: any) => s.project === c.project && s.service === c.service);
  if (containers.every((c: any) => c.state === 'running' || completed(c)) &&
      containers.some((c: any) => c.state === 'running'))
    return containers.length < (item.expected_containers || 0) ? 'partial' : 'running';
  if (containers.every((c: any) => !c.active)) return 'stopped';
  return 'partial';
}
export function bytes(value: number) {
  if (value == null) return '—';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let n = 0;
  while (value >= 1024 && n < 4) {
    value /= 1024;
    n++;
  }
  return value.toFixed(n ? 1 : 0) + ' ' + units[n];
}

export function workflowDefinitions(nodes: any[]): any[] {
  return nodes.flatMap((node) => [node, ...workflowDefinitions(node.children || [])]);
}

@Injectable({ providedIn: 'root' })
export class View {
  private i18n = inject(I18n);
  state = (value: string) => (STATES.has(value) ? this.i18n.t('states.' + value) : value || '—');
  when = (value: string) =>
    value
      ? new Intl.DateTimeFormat(this.i18n.localeTag(), {
          month: 'numeric',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        }).format(new Date(value))
      : '—';
  time = (value: string) =>
    new Intl.DateTimeFormat(this.i18n.localeTag(), {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    }).format(new Date(value));
  text = (item: any, field = 'title'): string =>
    item?.[field + '_key'] ? this.i18n.t(item[field + '_key']) : item?.[field] || '';
  title = (item: any) => this.text(item) || this.i18n.t('experiments.untitled');
  label = (field: any) => this.text(field, 'label');
  purpose = (value: string) =>
    ['adapt', 'generate', 'infer', 'judge'].includes(value)
      ? this.i18n.t('purpose.' + value)
      : value || this.i18n.t('purpose.unset');
  subtitle = (item: any) => this.purpose(item?.purpose) + (item?.note ? ' · ' + item.note : '');
  components = (site: any): string[] => {
    const labels: Record<string, string> = {
      infra: 'services.coredns', mail: 'catalog.mail', website: 'services.website',
      analysis: 'services.serena', ground: 'services.ground', display: 'services.vnc',
      sandbox: 'services.sandbox',
    };
    return (site?.projects || []).map((group: string) => labels[group] ? this.i18n.t(labels[group]) : group);
  };
  taskTitle = (run: any, catalog: any) => {
    const task = workflowDefinitions(catalog?.tasks || []).find(
      (t: any) => run?.entrypoint === t.entrypoint || run?.entrypoint?.endsWith('/' + t.entrypoint),
    );
    return task ? this.text(task) : this.i18n.t('workflows.customTask');
  };
  experimentTitle = (directory: string, items: any[]) => {
    const experiment = items.find((item) => item.directory === directory);
    return experiment
      ? this.title(experiment) + ' · ' + this.subtitle(experiment)
      : this.i18n.t('experiments.untitled');
  };
}
