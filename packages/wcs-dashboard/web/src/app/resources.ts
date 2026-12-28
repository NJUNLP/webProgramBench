import { I18n } from './i18n';
import { View } from './view';
import { Component, ViewChild, inject, signal } from '@angular/core';
import { Api } from './api';
import { UI, Action, ResultView } from './shared';
import { MatIcon } from '@angular/material/icon';
import { AllocationMap } from './allocation-map';
import { bytes, tone } from './view';

@Component({
  selector: 'wcs-resources',
  imports: [...UI, Action, ResultView, MatIcon, AllocationMap],
  template: `
    <header class="page-title">
      <div>
        <p class="eyebrow">{{ 'resources.localHost' | translate }}</p>
        <h1>{{ 'nav.resources' | translate }}</h1>
      </div>
      <button mat-button (click)="refresh()">
        <mat-icon>refresh</mat-icon> {{ 'common.refresh' | translate }}
      </button>
    </header>
    <nav class="tabs">
      @for (
        t of ['resources.capacity', 'resources.allocations', 'resources.diagnostics'];
        track t
      ) {
        <button mat-button [class.selected]="tab() === t" (click)="tab.set(t)">
          {{ t | translate }}
        </button>
      }
    </nav>
    @if (tab() === 'resources.capacity') {
      @if (!host()) {
        <div class="skeleton-panel">{{ 'resources.loadingHost' | translate }}</div>
      } @else if (host()?.exit_code) {
        <wcs-result [value]="host()" />
      } @else {
        <div class="capacity-grid">
          <article class="capacity-card">
            <span>{{ 'resources.cpuUsage' | translate }}</span
            ><strong>{{ h()?.cpu?.busy_percent | number: '1.1-1' }}<small>%</small></strong
            ><mat-progress-bar mode="determinate" [value]="h()?.cpu?.busy_percent" /><small>{{
              h()?.hostname
            }}</small>
          </article>
          <article class="capacity-card">
            <span>{{ 'resources.availableMemory' | translate }}</span
            ><strong>{{ bytes(h()?.memory?.available_bytes) }}</strong
            ><mat-progress-bar mode="determinate" [value]="h()?.memory?.used_percent" /><small>{{
              'common.totalBytes' | translate: { value: bytes(h()?.memory?.total_bytes) }
            }}</small>
          </article>
          <article class="capacity-card">
            <span>{{ 'resources.dockerObjects' | translate }}</span
            ><strong
              ><span>{{
                'resources.containerCount'
                  | translate: { count: actual()?.result?.data?.containers?.length ?? '—' }
              }}</span></strong
            ><small>{{
              'resources.networkVolumeCount'
                | translate
                  : {
                      networks: actual()?.result?.data?.networks?.length ?? '—',
                      volumes: actual()?.result?.data?.volumes?.length ?? '—',
                    }
            }}</small>
          </article>
        </div>
        <section class="panel">
          <h2>{{ 'resources.diskSpace' | translate }}</h2>
          <table>
            <thead>
              <tr>
                <th>{{ 'resources.disk' | translate }}</th>
                <th>{{ 'resources.usage' | translate }}</th>
                <th>{{ 'resources.availableTotal' | translate }}</th>
              </tr>
            </thead>
            <tbody>
              @for (d of h()?.filesystems || []; track d.mountpoint) {
                <tr>
                  <td>
                    <b>{{ diskName(d) }}</b
                    ><small class="secondary">{{ d.mountpoint }}</small>
                  </td>
                  <td>
                    <div class="meter">
                      <mat-progress-bar mode="determinate" [value]="d.used_percent" /><span
                        >{{ d.used_percent | number: '1.0-0' }}%</span
                      >
                    </div>
                  </td>
                  <td>{{ bytes(d.available_bytes) }} / {{ bytes(d.total_bytes) }}</td>
                </tr>
              }
            </tbody>
          </table>
        </section>
      }
    }
    @if (tab() === 'resources.allocations') {
      <wcs-allocation-map />
    }
    @if (tab() === 'resources.diagnostics') {
      <section class="panel">
        <h2>{{ 'resources.composeCheck' | translate }}</h2>
        <mat-form-field class="wide"
          ><mat-label>{{ 'resources.chooseExperiment' | translate }}</mat-label
          ><mat-select [(ngModel)]="selected" (selectionChange)="loadProjects()">
            @for (e of current(); track e.directory) {
              <mat-option [value]="e.directory"
                >{{ view.title(e) }} · {{ view.subtitle(e) }}</mat-option
              >
            }
          </mat-select></mat-form-field
        >
        <mat-form-field
          ><mat-label>{{ 'resources.project' | translate }}</mat-label
          ><mat-select [(ngModel)]="project">
            @for (p of projects(); track p.name) {
              <mat-option [value]="p">{{ p.group }}</mat-option>
            }
          </mat-select></mat-form-field
        >
        @if (project) {
          <div class="row">
            <wcs-action
              [label]="'resources.plan' | translate"
              package="wcs-resource-manager"
              [argv]="['compose', 'parse', project.file]"
              (completed)="tool.set($event)"
            /><wcs-action
              [label]="'resources.conflicts' | translate"
              package="wcs-resource-manager"
              [argv]="['compose', 'conflicts', project.file]"
              (completed)="tool.set($event)"
            /><wcs-action
              [label]="'resources.actual' | translate"
              package="wcs-resource-manager"
              [argv]="['compose', 'actual', project.name]"
              (completed)="tool.set($event)"
            />
          </div>
        }
        <wcs-result [value]="tool()" />
        @if (tool()?.result?.data) {
          <details>
            <summary>{{ 'resources.rawDiagnostics' | translate }}</summary>
            <pre>{{ tool()?.result | json }}</pre>
          </details>
        }
      </section>
    }
  `,
})
export class Resources {
  @ViewChild(AllocationMap) allocationMap?: AllocationMap;
  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  host = signal<any>(null);
  actual = signal<any>(null);
  inventory = signal<any>(null);
  tool = signal<any>(null);
  tab = signal('resources.capacity');
  projects = signal<any[]>([]);
  selected = '';
  project: any = null;
  bytes = bytes;
  state = this.view.state;
  tone = tone;
  constructor() {
    this.refresh();
  }
  refresh() {
    this.allocationMap?.refresh();
    for (const [p, t] of [
      ['resources/host', this.host],
      ['resources/actual', this.actual],
      ['experiments', this.inventory],
    ] as const)
      this.api
        .get(p)
        .then((v) => t.set(v))
        .catch((e) => this.api.error(e));
  }
  h() {
    return this.host()?.result?.data?.host;
  }
  data() {
    return this.inventory()?.result?.data;
  }
  current() {
    return (this.data()?.batches || []).filter((e: any) => e.reservation_state !== 'released');
  }
  diskName(d: any) {
    return d.mountpoint === '/'
      ? this.i18n.t('resources.systemDisk')
      : d.mountpoint === '/home'
        ? this.i18n.t('resources.workDisk')
        : this.i18n.t('resources.dataDisk');
  }
  loadProjects() {
    const e = this.current().find((v: any) => v.directory === this.selected);
    this.projects.set(e?.projects || []);
    this.project = null;
  }
}
