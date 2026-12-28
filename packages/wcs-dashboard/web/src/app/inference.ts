import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injector,
  TemplateRef,
  ViewChild,
  afterNextRender,
  computed,
  inject,
  signal,
} from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { MatDialog, MatDialogModule, MatDialogRef } from '@angular/material/dialog';
import { MatIcon } from '@angular/material/icon';
import { MatMenuModule } from '@angular/material/menu';
import { MatSortModule, Sort } from '@angular/material/sort';
import { MatTooltip } from '@angular/material/tooltip';
import { Api } from './api';
import { Pager, ViewportGrid } from './paging';
import { UI } from './shared';

type State = 'queued' | 'running' | 'completed' | 'committed' | 'failed' | 'cleanup' | 'cancelling' | 'cancelled';
type StatusFilter = 'all' | 'queued' | 'running' | 'completed' | 'attention';
type Action = 'retry' | 'restart' | 'cancel' | 'release' | 'commit' | 'delete';
type DetailTab = 'progress' | 'logs' | 'artifacts' | 'attempts';
type LogSource = 'harness' | 'workflow';
interface HarnessLog {
  sessions: { id: string; ordinal: number }[];
  session: string | null;
  content: string | null;
  older_end: number | null;
  newer_end: number | null;
}
interface ModelRuns {
  model: string;
  repetitions: number;
}
interface Combination extends ModelRuns {
  harness: string;
}
interface Preset {
  id: string;
  name: string;
  models: ModelRuns[];
}
interface EnabledPreset {
  preset: string;
  harness: string;
}
interface Batch {
  id: string;
  title: string;
  site: string;
  site_title: string;
  created: string;
}
interface Attempt {
  id: string;
  state: State;
}
interface Run {
  id: string;
  trial: string;
  attempt?: string;
  batch: Batch;
  model: string;
  harness: string;
  repetition: number;
  state: State;
  stage: number;
  retryable?: boolean;
  restartable?: boolean;
  committable?: boolean;
  deletable?: boolean;
  manually_committed?: boolean;
  started?: string;
  ended?: string;
  directory?: string;
  error?: string;
  image?: string;
  trajectory?: string;
  attempts: Attempt[];
}
interface Recipe {
  recipe: string;
  title: string;
  models: string[];
}
interface Model {
  value: string;
  label: string;
  provider: string;
}
interface Options {
  task: string;
  recipes: Recipe[];
  models: Model[];
  harnesses: string[];
  max_retries: number;
  presets: Preset[];
}

const STAGES = ['prepare', 'execute', 'save', 'release'];
const STATES: Record<State, { icon: string; tone: string }> = {
  queued: { icon: 'schedule', tone: 'neutral' },
  running: { icon: 'play_arrow', tone: 'running' },
  completed: { icon: 'check', tone: 'completed' },
  committed: { icon: 'inventory_2', tone: 'completed' },
  failed: { icon: 'error_outline', tone: 'failed' },
  cleanup: { icon: 'warning_amber', tone: 'warning' },
  cancelling: { icon: 'hourglass_top', tone: 'warning' },
  cancelled: { icon: 'block', tone: 'neutral' },
};
const ACTIONS: Action[] = ['retry', 'commit', 'restart', 'cancel', 'release', 'delete'];
const ACTION_ICONS: Record<Action, string> = {
  retry: 'replay',
  restart: 'restart_alt',
  cancel: 'stop_circle',
  release: 'power_settings_new',
  commit: 'inventory_2',
  delete: 'delete',
};
const ACTIVE_ACTIONS = {
  cancel: ['queued', 'running'],
  release: ['cleanup'],
} satisfies Record<'cancel' | 'release', State[]>;
const ACTIVE: State[] = ['queued', 'running', 'cancelling'];

function matchesStatus(run: Run, filter: StatusFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'attention') return ['failed', 'cleanup', 'cancelled'].includes(run.state);
  if (filter === 'running') return run.state === 'running' || run.state === 'cancelling';
  if (filter === 'completed') return run.state === 'completed';
  return run.state === filter;
}

@Component({
  selector: 'wcs-inference',
  imports: [
    ...UI,
    RouterLink,
    MatDialogModule,
    MatIcon,
    MatMenuModule,
    MatSortModule,
    MatTooltip,
    Pager,
    ViewportGrid,
  ],
  templateUrl: './inference.html',
  styleUrl: './inference.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Inference {
  private route = inject(ActivatedRoute);
  private dialog = inject(MatDialog);
  private api = inject(Api);
  private injector = inject(Injector);
  @ViewChild('logOutput') private logOutput?: ElementRef<HTMLPreElement>;
  readonly directory = this.route.snapshot.queryParamMap.get('directory') || '';
  private readonly queryDirectory = 'directory=' + encodeURIComponent(this.directory);
  readonly options = signal<Options | null>(null);
  readonly task = computed(() => this.options()?.task);
  readonly models = computed(() => this.options()?.models ?? []);
  readonly harnesses = computed(() => this.options()?.harnesses ?? []);
  readonly recipes = computed(() => this.options()?.recipes ?? []);
  readonly stages = STAGES;
  readonly states = STATES;
  readonly actions = ACTIONS;
  readonly actionIcons = ACTION_ICONS;
  readonly statusOptions = [
    { key: 'queued', icon: 'schedule', tone: 'neutral' },
    { key: 'running', icon: 'play_circle', tone: 'running' },
    { key: 'completed', icon: 'check_circle', tone: 'completed' },
    { key: 'attention', icon: 'error_outline', tone: 'warning' },
  ] as const;
  readonly detailTabs: DetailTab[] = ['progress', 'logs', 'artifacts', 'attempts'];
  readonly batches = signal<Batch[]>([]);
  readonly runs = signal<Run[]>([]);
  readonly limit = signal<number | null>(null);
  readonly limitDraft = signal<number | null>(null);
  readonly savingLimit = signal(false);
  readonly batch = signal('active');
  readonly status = signal<StatusFilter>('all');
  readonly model = signal('');
  readonly query = signal('');
  readonly page = signal(0);
  readonly size = signal(7);
  readonly sort = signal<Sort>({ active: '', direction: '' });
  readonly selected = signal(new Set<string>());
  readonly activeRun = signal<string | null>(null);
  readonly detailTab = signal<DetailTab>('progress');
  readonly pendingAction = signal<Action | null>(null);
  readonly pendingActionCount = signal(0);
  readonly pendingBatch = signal(false);
  readonly notice = signal<{ key: string; count: number } | null>(null);
  readonly error = signal<unknown>(null);
  readonly focused = computed(() => this.runs().find((run) => run.id === this.activeRun()));
  readonly currentLog = signal<string | null>(null);
  readonly logId = signal<string | null>(null);
  readonly logSource = signal<LogSource>('harness');
  readonly logLoading = signal(false);
  readonly harnessLog = signal<HarnessLog | null>(null);
  private logRequest = 0;
  private refreshing = false;
  private nextBatch: string | null = null;
  readonly now = signal(Date.now());
  readonly inScope = computed(() => {
    const query = this.query().trim().toLowerCase();
    const batch = this.batch();
    const runs = this.runs();
    const active = new Set(
      runs.filter((run) => ACTIVE.includes(run.state)).map((run) => run.batch.id),
    );
    if (!active.size && this.batches()[0]) active.add(this.batches()[0].id);
    return runs.filter(
      (run) =>
        (batch === 'all' ||
          (batch === 'active' ? active.has(run.batch.id) : run.batch.id === batch)) &&
        (!this.model() || run.model === this.model()) &&
        (!query ||
          [run.batch.site, run.batch.site_title, run.batch.title, run.model, run.harness].some(
            (value) => value.toLowerCase().includes(query),
          )),
    );
  });
  readonly counts = computed(() =>
    Object.fromEntries(
      this.statusOptions.map(({ key }) => [
        key,
        this.inScope().filter((run) => matchesStatus(run, key)).length,
      ]),
    ),
  );
  readonly workCount = computed(
    () => this.runs().filter((run) => ['running', 'cancelling'].includes(run.state)).length,
  );
  readonly filtered = computed(() => {
    const rows = this.inScope().filter((run) => matchesStatus(run, this.status()));
    const { active, direction } = this.sort();
    if (!direction) return rows;
    const sign = direction === 'asc' ? 1 : -1;
    return rows.sort(
      (a, b) =>
        sign *
        (active === 'model' ? a.model.localeCompare(b.model) : this.elapsed(a) - this.elapsed(b)),
    );
  });
  readonly pageIndex = computed(() =>
    Math.min(this.page(), Math.max(0, Math.ceil(this.filtered().length / this.size()) - 1)),
  );
  readonly shown = computed(() => {
    const start = this.pageIndex() * this.size();
    return this.filtered().slice(start, start + this.size());
  });
  readonly selectedRows = computed(() => this.runs().filter((run) => this.selected().has(run.id)));
  readonly selectedOnPage = computed(
    () => this.shown().filter((run) => this.selected().has(run.id)).length,
  );
  readonly actionCounts = computed(() =>
    Object.fromEntries(
      this.actions.map((action) => [
        action,
        this.selectedRows().filter((row) => this.canAct(row, action)).length,
      ]),
    ),
  );

  wizardStep = signal(1);
  draftName = '';
  draftRecipe = '';
  draftHours = 6;
  draftMaxRetries: number | null = null;
  draftIncludeEndpoints = true;
  draftIncludeDatabaseContracts = true;
  draftIncludeLiveReference = true;
  readonly presets = signal<Preset[]>([]);
  readonly enabledPresets = signal<EnabledPreset[]>([]);
  readonly savingPreset = signal(false);
  presetDraft: Omit<Preset, 'id'> & { id?: string } = { name: '', models: [] };
  private batchDialog?: MatDialogRef<unknown>;

  constructor() {
    if (!this.directory) return;
    void this.loadOptions();
    void this.refresh();
    const interval = setInterval(() => void this.refresh(), 4000);
    inject(DestroyRef).onDestroy(() => clearInterval(interval));
  }

  private async loadOptions() {
    try {
      const options: Options = await this.api.get('tasks/inference/options?' + this.queryDirectory);
      this.options.set(options);
      this.presets.set(options.presets ?? []);
    } catch (error) {
      this.api.error(error);
    }
  }

  async refresh() {
    if (this.refreshing) return;
    this.refreshing = true;
    try {
      const snapshot = await this.api.get('tasks/inference?' + this.queryDirectory);
      if (this.limitDraft() === this.limit()) this.limitDraft.set(snapshot.limit);
      this.limit.set(snapshot.limit);
      this.batches.set(snapshot.batches);
      this.runs.set(snapshot.runs);
      const batch = this.batch();
      if (batch !== 'active' && batch !== 'all' && !snapshot.batches.some((item: Batch) => item.id === batch)) {
        this.batch.set('active');
      }
      this.now.set(Date.now());
      if (this.nextBatch && this.batches().some((batch) => batch.id === this.nextBatch)) {
        this.batch.set(this.nextBatch);
        this.nextBatch = null;
      }
      this.error.set(null);
      if (this.detailTab() === 'logs' && this.logSource() === 'workflow' &&
          this.logId() && this.focused()?.state === 'running') {
        await this.loadLogs(this.logId(), false);
      }
    } catch (error) {
      this.error.set(error);
    } finally {
      this.refreshing = false;
    }
  }

  get limitChanged(): boolean {
    const draft = this.limitDraft();
    return draft !== null && Number.isSafeInteger(draft) && draft >= 1 && draft !== this.limit();
  }

  async updateCapacity() {
    if (!this.limitChanged || this.savingLimit()) return;
    this.savingLimit.set(true);
    try {
      const { limit } = await this.api.send(
        'tasks/inference/capacity',
        {
          directory: this.directory,
          limit: this.limitDraft(),
        },
        'PUT',
      );
      this.limit.set(limit);
      this.limitDraft.set(limit);
      this.notice.set({ key: 'capacity', count: limit });
    } catch (error) {
      this.api.error(error);
    } finally {
      this.savingLimit.set(false);
    }
  }

  elapsed(run: Run): number {
    return run.started
      ? Math.max(
          0,
          Math.floor(
            ((run.ended ? Date.parse(run.ended) : this.now()) - Date.parse(run.started)) / 60000,
          ),
        )
      : 0;
  }

  selectStatus(status: StatusFilter) {
    this.status.set(this.status() === status ? 'all' : status);
    this.page.set(0);
  }

  select(rows: Run[], checked: boolean) {
    const next = new Set(this.selected());
    for (const row of rows) {
      if (checked) next.add(row.id);
      else next.delete(row.id);
    }
    this.selected.set(next);
    this.notice.set(null);
  }

  clearSelection() {
    this.selected.set(new Set());
  }

  stateInfo(state: State) {
    return STATES[state];
  }

  stageInfo(run: Run, index: number): { icon: string; tone: string } {
    if (index < run.stage || run.state === 'completed') return STATES.completed;
    if (index === run.stage) return STATES[run.state];
    return { icon: 'radio_button_unchecked', tone: 'neutral' };
  }

  openRun(run: Run) {
    this.activeRun.set(run.id);
    this.detailTab.set('progress');
    this.logId.set(null);
    this.currentLog.set(null);
    this.harnessLog.set(null);
    this.logLoading.set(false);
  }

  previewLogs(run: Run) {
    this.openRun(run);
    void this.openLogs(run.attempt);
  }

  openTab(tab: DetailTab) {
    this.detailTab.set(tab);
    if (tab === 'logs') void this.openLogs(this.focused()?.attempt);
  }

  async openLogs(attempt?: string) {
    this.detailTab.set('logs');
    this.logId.set(attempt ?? null);
    this.currentLog.set(null);
    this.harnessLog.set(null);
    await this.showLogSource('harness');
  }

  async showLogSource(source: LogSource) {
    this.logSource.set(source);
    this.logRequest++;
    this.logLoading.set(false);
    if (source === 'harness') {
      if (!this.harnessLog()) await this.loadHarnessLog();
    } else if (this.logId()) {
      await this.loadLogs(this.logId(), true);
    }
  }

  async loadHarnessLog(session?: string | null, end?: number | null) {
    const attempt = this.logId();
    if (!attempt) return;
    const request = ++this.logRequest;
    const query = new URLSearchParams(this.queryDirectory);
    if (session) query.set('session', session);
    if (end != null) query.set('end', String(end));
    this.logLoading.set(true);
    try {
      const log: HarnessLog = await this.api.get('tasks/inference/' + attempt + '/harness-logs?' + query);
      if (request !== this.logRequest || this.logId() !== attempt) return;
      this.harnessLog.set(log);
      afterNextRender({
        write: () => {
          const output = this.logOutput?.nativeElement;
          if (output && request === this.logRequest)
            output.scrollTop = log.newer_end === null ? output.scrollHeight : 0;
        },
      }, { injector: this.injector });
    } catch (error) {
      if (request === this.logRequest && this.logId() === attempt) this.api.error(error);
    } finally {
      if (request === this.logRequest && this.logId() === attempt) this.logLoading.set(false);
    }
  }

  private async loadLogs(attempt: string | null, reportError: boolean) {
    try {
      const data = await this.api.get(
        'tasks/inference/' + attempt + '/logs?' + this.queryDirectory,
      );
      if (attempt === this.logId()) {
        this.currentLog.set(
          data.logs
            .map(
              (entry: { time: string; message: string }) =>
                new Date(entry.time).toLocaleTimeString() + '  ' + entry.message,
            )
            .join('\n'),
        );
      }
    } catch (error) {
      if (reportError) this.api.error(error);
    }
  }

  doAction(action: Action, confirmation: TemplateRef<unknown>) {
    const rows = this.selectedRows().filter((row) => this.canAct(row, action));
    if (!rows.length || this.pendingAction()) return;
    this.pendingAction.set(action);
    this.pendingActionCount.set(rows.length);
    this.dialog
      .open(confirmation, { width: '410px' })
      .afterClosed()
      .subscribe(async (confirmed) => {
        try {
          if (confirmed) await this.applyAction(action, rows);
        } catch (error) {
          this.api.error(error);
        } finally {
          this.pendingAction.set(null);
          this.pendingActionCount.set(0);
        }
      });
  }

  private async applyAction(action: Action, rows: Run[]) {
    const result = await this.api.send('tasks/inference/actions', {
      directory: this.directory,
      action,
      targets: rows.map((row) => ({ batch: row.batch.id, trial: row.trial, attempt: row.attempt })),
    });
    const completed = result.items.filter(
      (item: { error?: string; skipped?: boolean }) => !item.error && !item.skipped,
    );
    const completedIds = new Set(
      completed.map((item: { batch: string; trial: string }) => item.batch + '/' + item.trial),
    );
    this.select(
      rows.filter((row) => completedIds.has(row.id)),
      false,
    );
    if (action === 'delete' && completedIds.has(this.activeRun() ?? '')) {
      this.activeRun.set(null);
    }
    this.notice.set({ key: action, count: completed.length });
    const error = result.items.find((item: { error?: string }) => item.error)?.error;
    if (error) this.api.error(error);
    await this.refresh();
  }

  private canAct(row: Run, action: Action) {
    if (action === 'retry') return !!row.retryable;
    if (action === 'commit') return !!row.committable;
    if (action === 'restart') return !!row.restartable;
    if (action === 'delete') return !!row.deletable;
    const states: State[] = ACTIVE_ACTIONS[action];
    return !!row.attempt && states.includes(row.state);
  }

  batchTitle(batch: Batch) {
    return batch.title || new Date(batch.created).toLocaleString();
  }

  get draftSite(): string {
    return this.recipes().find((recipe) => recipe.recipe === this.draftRecipe)?.title ?? '';
  }

  openWizard(template: TemplateRef<unknown>) {
    this.draftName = '';
    this.draftRecipe = this.recipes()[0]?.recipe ?? '';
    this.draftHours = 6;
    this.draftMaxRetries = this.options()?.max_retries ?? null;
    this.draftIncludeEndpoints = true;
    this.draftIncludeDatabaseContracts = true;
    this.draftIncludeLiveReference = true;
    this.enabledPresets.set([]);
    this.editPreset(this.presets()[0]?.id);
    this.wizardStep.set(1);
    this.batchDialog = this.dialog.open(template, {
      width: '1030px',
      maxWidth: 'calc(100vw - 24px)',
      maxHeight: 'calc(100dvh - 32px)',
    });
  }

  selectRecipe(recipe: string) {
    const previous = this.firstDraftModel();
    this.draftRecipe = recipe;
    if (!this.presetDraft.id && this.presetDraft.models.length === 1 &&
        this.presetDraft.models[0].model === previous) {
      this.presetDraft.models[0].model = this.firstDraftModel();
    }
  }

  private firstDraftModel(): string {
    const requested = this.recipes().find((recipe) => recipe.recipe === this.draftRecipe)?.models[0];
    return (this.models().find((m) => m.value === requested) ?? this.models()[0])?.value ?? '';
  }

  findPreset(id: string | undefined): Preset | undefined {
    return this.presets().find((preset) => preset.id === id);
  }

  editPreset(id?: string) {
    const preset = this.findPreset(id);
    this.presetDraft = preset
      ? { ...preset, models: preset.models.map((model) => ({ ...model })) }
      : { name: '', models: [{ model: this.firstDraftModel(), repetitions: 1 }] };
  }

  addPresetModel() {
    this.presetDraft.models = [
      ...this.presetDraft.models, { model: this.firstDraftModel(), repetitions: 1 },
    ];
  }

  removePresetModel(index: number) {
    this.presetDraft.models = this.presetDraft.models.filter((_, i) => i !== index);
  }

  private validModel(row: ModelRuns): boolean {
    return this.models().some((m) => m.value === row.model)
      && Number.isSafeInteger(row.repetitions) && row.repetitions >= 1;
  }

  get validPreset(): boolean {
    return !!this.presetDraft.name.trim() && this.presetDraft.models.length > 0
      && this.presetDraft.models.every((row) => this.validModel(row));
  }

  get presetChanged(): boolean {
    const saved = this.findPreset(this.presetDraft.id);
    const { name, models } = this.presetDraft;
    return !saved || saved.name !== name.trim() || models.length !== saved.models.length
      || models.some((row, index) =>
        row.model !== saved.models[index].model || row.repetitions !== saved.models[index].repetitions,
      );
  }

  async savePreset(enable = false) {
    if (!this.validPreset || this.savingPreset()) return;
    this.savingPreset.set(true);
    try {
      const old = this.findPreset(this.presetDraft.id);
      const preset: Preset = old && !this.presetChanged
        ? old
        : await this.api.send('tasks/inference/presets', {
            directory: this.directory,
            preset: this.presetDraft,
          }, 'PUT');
      this.presets.update((presets) =>
        old ? presets.map((item) => item.id === preset.id ? preset : item) : [...presets, preset],
      );
      this.editPreset(preset.id);
      if (enable) {
        const assigned = new Set(this.enabledPresets()
          .filter((item) => item.preset === preset.id).map((item) => item.harness));
        const harness = this.harnesses().find((name) => !assigned.has(name)) ?? this.harnesses()[0];
        this.enabledPresets.update((items) => [...items, { preset: preset.id, harness }]);
      }
    } catch (error) {
      this.api.error(error);
    } finally {
      this.savingPreset.set(false);
    }
  }

  async deletePreset() {
    const id = this.presetDraft.id;
    if (!id || this.savingPreset()) return;
    this.savingPreset.set(true);
    try {
      await this.api.send('tasks/inference/presets/' + id + '?' + this.queryDirectory, null, 'DELETE');
      this.presets.update((presets) => presets.filter((item) => item.id !== id));
      this.enabledPresets.update((items) => items.filter((item) => item.preset !== id));
      this.editPreset(this.presets()[0]?.id);
    } catch (error) {
      this.api.error(error);
    } finally {
      this.savingPreset.set(false);
    }
  }

  disablePreset(selection: EnabledPreset) {
    this.enabledPresets.update((items) => items.filter((item) => item !== selection));
  }

  get draftCombinations(): Combination[] {
    return this.enabledPresets().flatMap((item) =>
      (this.findPreset(item.preset)?.models ?? []).map((row) => ({ ...row, harness: item.harness })),
    );
  }

  get draftCount(): number {
    return this.draftCombinations.reduce((count, row) => count + row.repetitions, 0);
  }

  get validDraft(): boolean {
    const combinations = this.draftCombinations;
    return (
      !!this.draftRecipe &&
      combinations.length > 0 &&
      combinations.every((row) => this.validModel(row) && this.harnesses().includes(row.harness)) &&
      this.draftHours > 0 &&
      this.draftHours <= 24 &&
      this.draftMaxRetries !== null &&
      Number.isSafeInteger(this.draftMaxRetries) &&
      this.draftMaxRetries >= 0
    );
  }

  async submitBatch() {
    if (!this.validDraft || this.pendingBatch()) return;
    const combinations = this.draftCombinations;
    const count = this.draftCount;
    this.pendingBatch.set(true);
    try {
      const reply = await this.api.watch(
        await this.api.send('tasks/inference/batches', {
          directory: this.directory,
          recipe: this.draftRecipe,
          combinations,
          include_endpoints: this.draftIncludeEndpoints,
          include_database_contracts: this.draftIncludeDatabaseContracts,
          include_live_reference: this.draftIncludeLiveReference,
          timeout_seconds: Math.round(this.draftHours * 3600),
          max_retries: this.draftMaxRetries,
          name: this.draftName.trim(),
        }),
      );
      if (reply.exit_code) {
        this.api.error(reply.result.errors?.[0]?.message);
        return;
      }
      this.nextBatch = reply.result.data?.run_id ?? null;
      this.page.set(0);
      this.status.set('all');
      this.model.set('');
      this.query.set('');
      this.clearSelection();
      this.activeRun.set(null);
      this.batchDialog?.close();
      this.notice.set({ key: 'submit', count });
      await this.refresh();
    } catch (error) {
      this.api.error(error);
    } finally {
      this.pendingBatch.set(false);
    }
  }
}
