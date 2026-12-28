import { Component, TemplateRef, computed, inject, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { MatDialog, MatDialogModule } from '@angular/material/dialog';
import { MatIcon } from '@angular/material/icon';
import { Api } from './api';
import { UI, ResultView, Files } from './shared';
import { ViewportGrid, Pager } from './paging';
import { View, environment, tone } from './view';

type ExperimentOperation = 'stop' | 'destroy';

@Component({
  selector: 'wcs-tasks',
  imports: [...UI, RouterLink, MatIcon, ViewportGrid, Pager],
  templateUrl: './tasks-list.html',
})
export class Tasks {
  Object = Object;
  api = inject(Api);
  inventory = signal<any>(null);
  query = '';
  page = 0;
  size = signal(1);
  filtered() {
    return (this.inventory()?.items || []).filter((t: any) =>
      t.title.toLowerCase().includes(this.query.toLowerCase()),
    );
  }
  get currentPage() {
    return Math.min(this.page, Math.max(0, Math.ceil(this.filtered().length / this.size()) - 1));
  }
  paged() {
    return this.filtered().slice(
      this.currentPage * this.size(),
      (this.currentPage + 1) * this.size(),
    );
  }
  constructor() {
    this.refresh();
  }
  refresh() {
    this.api
      .get('tasks')
      .then((v) => this.inventory.set(v))
      .catch((e) => this.api.error(e));
  }
}

@Component({
  selector: 'wcs-task-create',
  imports: [...UI, RouterLink, MatIcon, ResultView],
  templateUrl: './task-create.html',
})
export class CreateTask {
  api = inject(Api);
  router = inject(Router);
  name = '';
  kind: 'general' | 'inference' | 'judge' = 'general';
  step = signal(0);
  pending = signal(false);
  result = signal<any>(null);
  async create() {
    this.pending.set(true);
    try {
      const reply = await this.api.watch(
        await this.api.send('tasks/create', { name: this.name.trim(), kind: this.kind }),
      );
      this.result.set(reply);
      if (!reply.exit_code)
        await this.router.navigate(['/tasks/detail'], {
          queryParams: { directory: reply.result.data.directory },
        });
    } catch (e) {
      this.api.error(e);
    } finally {
      this.pending.set(false);
    }
  }
}

@Component({
  selector: 'wcs-task-detail',
  imports: [...UI, RouterLink, MatIcon, MatDialogModule, ViewportGrid, Pager, ResultView, Files],
  templateUrl: './task-detail.html',
})
export class TaskDetail {
  api = inject(Api);
  dialog = inject(MatDialog);
  view = inject(View);
  route = inject(ActivatedRoute);
  directory = this.route.snapshot.queryParamMap.get('directory') || '';
  task = signal<any>(null);
  inventory = signal<any>(null);
  actual = signal<any>(null);
  tab = signal('experiments');
  binding = signal(false);
  selected = '';
  role = '';
  query = '';
  page = 0;
  size = signal(1);
  pending = signal<'bind' | ExperimentOperation | null>(null);
  result = signal<any>(null);
  batchSummary = computed(() => {
    const result = this.result()?.result;
    if (!result?.data) return null;
    if (result.command === 'task.experiments.stop')
      return { key: 'tasks.stoppedExperiments', data: result.data };
    if (result.command === 'task.experiments.destroy')
      return { key: 'tasks.destroyedExperiments', data: result.data };
    return null;
  });
  error = signal(false);
  showLocation = false;
  environment = environment;
  tone = tone;
  state = this.view.state;
  itemState(item: any) {
    if (!this.inventory()) return 'loading';
    if (this.inventory()?.exit_code) return 'unknown';
    return item.experiment ? environment(item.experiment, this.actual()) : 'missing';
  }
  associations = computed(() =>
    Object.entries(this.task()?.experiments || {}).map(([role, directory]) => ({
      role,
      directory,
      experiment: this.inventory()?.result?.data?.batches?.find(
        (e: any) => e.directory === directory,
      ),
    })),
  );
  experimentCount = computed(() => new Set(this.associations().map((item) => item.directory)).size);
  items() {
    const values = this.binding()
      ? (this.inventory()?.result?.data?.batches || [])
          .filter((e: any) => e.reservation_state !== 'released')
          .map((experiment: any) => ({ role: '', directory: experiment.directory, experiment }))
      : this.associations();
    return values.filter((item: any) =>
      (
        item.role +
        ' ' +
        (item.experiment
          ? this.view.title(item.experiment) + ' ' + this.view.subtitle(item.experiment)
          : '')
      )
        .toLowerCase()
        .includes(this.query.toLowerCase()),
    );
  }
  get currentPage() {
    return Math.min(this.page, Math.max(0, Math.ceil(this.items().length / this.size()) - 1));
  }
  paged() {
    return this.items().slice(this.currentPage * this.size(), (this.currentPage + 1) * this.size());
  }
  constructor() {
    this.refresh();
  }
  refresh() {
    this.error.set(false);
    this.api
      .get('tasks/presentation?directory=' + encodeURIComponent(this.directory))
      .then((v) => this.task.set(v))
      .catch((e) => {
        this.error.set(true);
        this.api.error(e);
      });
    this.api
      .get('experiments')
      .then((v) => this.inventory.set(v))
      .catch((e) => this.api.error(e));
    this.api
      .get('resources/actual')
      .then((v) => this.actual.set(v))
      .catch((e) => this.api.error(e));
  }
  beginBinding() {
    this.binding.set(true);
    this.selected = '';
    this.role = '';
    this.query = '';
    this.page = 0;
    this.result.set(null);
  }
  cancelBinding() {
    this.binding.set(false);
    this.query = '';
    this.page = 0;
  }
  choose(item: any) {
    this.selected = item.directory;
    if (!this.role) this.role = item.experiment?.purpose || '';
  }
  async bind() {
    this.pending.set('bind');
    try {
      const reply = await this.api.action('wcs-task', [
        'experiment',
        'bind',
        this.directory,
        this.role.trim(),
        this.selected,
      ]);
      this.result.set(reply);
      if (!reply.exit_code) {
        this.cancelBinding();
        this.refresh();
      }
    } catch (e) {
      this.api.error(e);
    } finally {
      this.pending.set(null);
    }
  }
  confirmDestroy(template: TemplateRef<unknown>) {
    this.dialog.open(template, { autoFocus: 'first-tabbable' }).afterClosed().subscribe((confirmed) => {
      if (confirmed) void this.manageExperiments('destroy');
    });
  }
  async manageExperiments(operation: ExperimentOperation) {
    this.pending.set(operation);
    this.result.set(null);
    try {
      const reply = await this.api.watch(
        await this.api.send('tasks/experiments/' + operation, { directory: this.directory }),
      );
      this.result.set(reply);
    } catch (error) {
      this.api.error(error);
    } finally {
      this.refresh();
      this.pending.set(null);
    }
  }
}
