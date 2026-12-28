import { I18n } from './i18n';
import { View } from './view';
import { Component, inject, signal, OnDestroy } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from './api';
import { UI } from './shared';
import { MatIcon } from '@angular/material/icon';
import { bytes, environment, tone } from './view';

@Component({
  selector: 'wcs-overview',
  imports: [...UI, RouterLink, MatIcon],
  template: `
    <header class="page-title">
      <div>
        <p class="eyebrow">{{ 'overview.workspace' | translate }}</p>
        <h1>{{ 'nav.overview' | translate }}</h1>
      </div>
      <div class="row">
        <button
          mat-icon-button
          [attr.aria-label]="'overview.refresh' | translate"
          (click)="refresh()"
        >
          <mat-icon>refresh</mat-icon></button
        ><a mat-flat-button routerLink="/experiments/new"
          ><mat-icon>add</mat-icon> {{ 'experiments.create' | translate }}</a
        >
      </div>
    </header>
    <section data-testid="resource-overview">
      <div class="section-heading">
        <h2>{{ 'overview.host' | translate }}</h2>
        <a mat-button routerLink="/resources"
          >{{ 'overview.resourceDetails' | translate }} <mat-icon iconPositionEnd>arrow_forward</mat-icon></a>
      </div>
      <div class="capacity-grid">
        @for (metric of metrics(); track metric.label) {
          <article class="capacity-card">
            <span>{{ metric.label }}</span
            ><strong>{{ metric.value }}</strong
            ><mat-progress-bar mode="determinate" [value]="metric.percent" /><small>{{
              metric.detail
            }}</small>
          </article>
        }
      </div>
      @if (host()?.exit_code) {
        <div class="inline-error">
          {{ 'overview.hostUnavailable' | translate }}
          <button mat-button (click)="refresh()">{{ 'common.retry' | translate }}</button>
        </div>
      }
    </section>
    <section data-testid="experiment-overview">
      <div class="section-heading">
        <h2>{{ 'overview.environments' | translate }}</h2>
        <a mat-button routerLink="/experiments"
          >{{ 'overview.viewExperiments' | translate }} <mat-icon iconPositionEnd>arrow_forward</mat-icon></a>
      </div>
      @if (!inventory()) {
        <div class="skeleton-panel">{{ 'overview.loadingExperiments' | translate }}</div>
      } @else if (inventory()?.exit_code) {
        <div class="inline-error">{{ 'overview.inventoryUnavailable' | translate }}</div>
      } @else {
        <div class="stat-grid">
          @for (s of experimentStats(); track s.key) {
            <a class="stat-card" routerLink="/experiments"
              ><span class="status-dot" [attr.data-tone]="s.tone"></span
              ><strong>{{ s.count }}</strong
              ><span>{{ s.label }}</span></a
            >
          }
        </div>
      }
    </section>
    <section data-testid="workflow-overview">
      <div class="section-heading">
        <h2>
          {{ 'nav.workflows' | translate }}
          @if (runs() && !runs()?.exit_code) {
            <small class="muted">{{
              'overview.runCount' | translate: { count: allRuns().length }
            }}</small>
          }
        </h2>
        <a mat-button routerLink="/experiments"
          >{{ 'overview.viewExperiments' | translate }} <mat-icon iconPositionEnd>arrow_forward</mat-icon></a>
      </div>
      @if (!runs()) {
        <div class="skeleton-panel">{{ 'overview.loadingTasks' | translate }}</div>
      } @else if (runs()?.exit_code) {
        <div class="empty-card compact">
          <mat-icon>schedule</mat-icon>
          <div>
            <h3>{{ 'overview.serviceDisconnected' | translate }}</h3>
            <a mat-button routerLink="/experiments">{{ 'overview.manageService' | translate }}</a>
          </div>
        </div>
      } @else {
        <div class="stat-grid">
          @for (s of workflowStats(); track s.key) {
            <a class="stat-card" routerLink="/experiments"
              ><span class="status-dot" [attr.data-tone]="s.tone"></span
              ><strong>{{ s.count }}</strong
              ><span>{{ s.label }}</span></a
            >
          }
        </div>
        <div class="attention-grid">
          <div class="panel">
            <h3>{{ 'overview.inProgress' | translate }}</h3>
            @for (run of activeRuns(); track run.run_id) {
              <a
                class="activity-row"
                [routerLink]="['/experiments/workflows/runs', run.run_id]"
                [queryParams]="{ directory: run.directory }"
                ><span class="activity-icon"><mat-icon>play_arrow</mat-icon></span
                ><span
                  ><b>{{ taskTitle(run, catalog()) }}</b
                  ><small>{{ experimentTitle(run.directory, experiments()) }}</small></span
                ><span class="badge" [attr.data-tone]="tone(run.state_type)">{{
                  state(run.state_type)
                }}</span></a
              >
            } @empty {
              <div class="calm-empty">
                <mat-icon>check</mat-icon><span>{{ 'overview.noActiveTasks' | translate }}</span>
              </div>
            }
          </div>
          <div class="panel">
            <h3>{{ 'overview.recentFailures' | translate }}</h3>
            @for (run of failedRuns(); track run.run_id) {
              <a
                class="activity-row"
                [routerLink]="['/experiments/workflows/runs', run.run_id]"
                [queryParams]="{ directory: run.directory }"
                ><span class="activity-icon bad"><mat-icon>warning</mat-icon></span
                ><span
                  ><b>{{ taskTitle(run, catalog()) }}</b
                  ><small>{{ experimentTitle(run.directory, experiments()) }}</small></span
                ><small>{{ when(run.created) }}</small></a
              >
            } @empty {
              <div class="calm-empty">
                <mat-icon>check</mat-icon><span>{{ 'overview.noFailures' | translate }}</span>
              </div>
            }
          </div>
        </div>
      }
    </section>
    <footer class="page-footer">
      {{ 'overview.updated' | translate: { time: updated() ? view.time(updated()) : '—' } }}
    </footer>
  `,
})
export class Overview implements OnDestroy {
  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  host = signal<any>(null);
  inventory = signal<any>(null);
  actual = signal<any>(null);
  runs = signal<any>(null);
  catalog = signal<any>(null);
  updated = signal('');
  state = this.view.state;
  tone = tone;
  when = this.view.when;
  taskTitle = this.view.taskTitle;
  experimentTitle = this.view.experimentTitle;
  timer = setInterval(() => {
    if (!document.hidden) this.refresh();
  }, 10000);
  constructor() {
    this.api
      .get('catalog')
      .then((v) => this.catalog.set(v))
      .catch((e) => this.api.error(e));
    this.refresh();
  }
  refresh() {
    for (const [path, target] of [
      ['resources/host', this.host],
      ['experiments', this.inventory],
      ['resources/actual', this.actual],
      ['overview/workflows', this.runs],
    ] as const) {
      this.api
        .get(path)
        .then((v) => {
          target.set(v);
          this.updated.set(new Date().toISOString());
        })
        .catch((e) => this.api.error(e));
    }
  }
  experiments() {
    return this.inventory()?.result?.data?.batches || [];
  }
  metrics() {
    const h = this.host()?.result?.data?.host;
    const m = h?.memory;
    const disk = h?.filesystems?.find((d: any) => d.mountpoint === '/') || h?.filesystems?.[0];
    return [
      {
        label: this.i18n.t('overview.cpu'),
        value: h ? Number(h.cpu.busy_percent).toFixed(1) + '%' : '—',
        percent: h?.cpu.busy_percent || 0,
        detail: h
          ? this.i18n.t('overview.cores', { count: h.cpu.logical_cores })
          : this.i18n.t('common.loading'),
      },
      {
        label: this.i18n.t('overview.memory'),
        value: m ? this.i18n.t('common.availableBytes', { value: bytes(m.available_bytes) }) : '—',
        percent: m ? 100 * (1 - m.available_bytes / m.total_bytes) : 0,
        detail: m
          ? this.i18n.t('common.totalBytes', { value: bytes(m.total_bytes) })
          : this.i18n.t('common.loading'),
      },
      {
        label: this.i18n.t('resources.systemDisk'),
        value: disk
          ? this.i18n.t('common.availableBytes', { value: bytes(disk.available_bytes) })
          : '—',
        percent: disk ? (100 * disk.used_bytes) / disk.total_bytes : 0,
        detail: disk
          ? this.i18n.t('common.totalBytes', { value: bytes(disk.total_bytes) })
          : this.i18n.t('common.loading'),
      },
    ];
  }
  experimentStats() {
    const items = this.experiments().filter((e: any) => e.reservation_state !== 'released');
    const count = (keys: string[]) =>
      items.filter((e: any) => keys.includes(environment(e, this.actual()))).length;
    return [
      {
        key: 'all',
        label: this.i18n.t('overview.currentExperiments'),
        count: items.length,
        tone: 'neutral',
      },
      {
        key: 'running',
        label: this.i18n.t('states.RUNNING'),
        count: this.actual()?.exit_code || !this.actual() ? '—' : count(['running']),
        tone: 'good',
      },
      {
        key: 'prepared',
        label: this.i18n.t('overview.readyStopped'),
        count: this.actual()?.exit_code || !this.actual() ? '—' : count(['prepared', 'stopped']),
        tone: 'neutral',
      },
      {
        key: 'attention',
        label: this.i18n.t('overview.attention'),
        count: count(['missing', 'unhealthy', 'partial', 'closing']),
        tone: 'warn',
      },
    ];
  }
  allRuns() {
    return this.runs()?.result?.data?.runs || [];
  }
  workflowStats() {
    const r = this.allRuns();
    const count = (keys: string[]) => r.filter((v: any) => keys.includes(v.state_type)).length;
    return [
      {
        key: 'RUNNING',
        label: this.i18n.t('common.working'),
        count: count(['RUNNING', 'CANCELLING']),
        tone: 'good',
      },
      {
        key: 'SCHEDULED',
        label: this.i18n.t('states.PENDING'),
        count: count(['SCHEDULED', 'PENDING']),
        tone: 'neutral',
      },
      {
        key: 'COMPLETED',
        label: this.i18n.t('states.COMPLETED'),
        count: count(['COMPLETED']),
        tone: 'completed',
      },
      {
        key: 'FAILED',
        label: this.i18n.t('overview.failedCrashed'),
        count: count(['FAILED', 'CRASHED']),
        tone: 'bad',
      },
    ];
  }
  activeRuns() {
    return this.allRuns()
      .filter((r: any) => ['RUNNING', 'CANCELLING', 'SCHEDULED', 'PENDING'].includes(r.state_type))
      .slice(0, 3);
  }
  failedRuns() {
    return this.allRuns()
      .filter((r: any) => ['FAILED', 'CRASHED'].includes(r.state_type))
      .slice(0, 3);
  }
  ngOnDestroy() {
    clearInterval(this.timer);
  }
}
