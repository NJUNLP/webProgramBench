import { I18n } from './i18n';
import { View, tone, workflowDefinitions } from './view';
import { ChangeDetectorRef, Component, computed, inject, signal, OnDestroy, TemplateRef } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Api } from './api';
import { UI, Action, ResultView, Files } from './shared';
import { MatIcon } from '@angular/material/icon';
import { MatDialog, MatDialogModule } from '@angular/material/dialog';
import { ViewportGrid } from './paging';
import { WorkflowGraph } from './workflow-graph';
import { SourcePreview } from './file-previews';
import { WorkflowTree } from './workflow-tree';
import {
  defaultParameters,
  workflowPlan,
  runtimeWorkflowGraph,
  updateModelDefaults,
  modelValues,
} from './workflow-plan';

// Both contexts use the same native Prefect views and node editor.
function contextFor(route: ActivatedRoute) {
  const kind = route.snapshot.data['context'] === 'task' ? 'task' : 'experiment';
  return {
    kind,
    home: kind === 'task' ? '/tasks' : '/experiments',
    detail: kind === 'task' ? '/tasks/detail' : '/experiments/detail',
    workflows: kind === 'task' ? '/tasks/workflows' : '/experiments/workflows',
    presentation: kind === 'task' ? 'tasks/presentation' : 'experiments/presentation',
  };
}

@Component({
  selector: 'wcs-workflows',
  imports: [...UI, RouterLink, Action, ResultView, MatIcon, ViewportGrid],
  templateUrl: './workflows-list.html',
})
export class Workflows implements OnDestroy {
  private detector = inject(ChangeDetectorRef);
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  context = contextFor(this.route);
  router = inject(Router);
  directory = this.route.snapshot.queryParamMap.get('directory') || '';
  filter = '';
  page = 0;
  pageSize = signal(0);
  Math = Math;
  catalog = signal<any>(null);
  experiment = signal<any>(null);
  runs = signal<any>(null);
  visibleRuns = computed(() => (this.runs()?.result?.data?.runs || []).slice(0, this.pageSize()));
  server = signal<any>(null);
  infrastructure = signal<any>(null);
  infrastructureOpen = signal(false);
  state = this.view.state;
  tone = tone;
  when = this.view.when;
  taskTitle = this.view.taskTitle;
  private request = 0;
  private query = '';
  private timer = setInterval(() => {
    if (!document.hidden) {
      this.refresh();
      if (this.infrastructureOpen()) this.loadInfrastructure();
    }
  }, 5000);
  constructor() {
    if (!this.directory) {
      this.router.navigate([this.context.home]);
      return;
    }
    this.api
      .get('catalog?context=' + this.context.kind)
      .then((v) => this.catalog.set(v))
      .catch((e) => this.api.error(e));
    this.api
      .get(this.context.presentation + '?directory=' + encodeURIComponent(this.directory))
      .then((v) => this.experiment.set(v));
    // The new list must be measured before its first request. Guessing a page
    // size can paint too many rows while navigation/layout is still settling.
  }
  resize(size: number) {
    if (size !== this.pageSize()) {
      this.pageSize.set(size);
      this.page = 0;
      this.refresh();
      // ResizeObserver runs before paint. Reconcile the measured capacity now,
      // rather than leaving the old rows until zoneless change detection's RAF.
      this.detector.detectChanges();
    }
  }
  refresh() {
    if (!this.directory || !this.pageSize() || this.infrastructureOpen()) return;
    const query =
      'workflows?directory=' +
      encodeURIComponent(this.directory) +
      '&offset=' +
      this.page * this.pageSize() +
      '&limit=' +
      this.pageSize() +
      (this.filter ? '&state=' + this.filter : '');
    const request = ++this.request;
    if (query !== this.query) this.runs.set(null);
    this.query = query;
    this.api
      .get(query)
      .then((v) => {
        if (request === this.request) this.runs.set(v);
      })
      .catch((e) => {
        if (request === this.request) this.api.error(e);
      });
  }
  showInfrastructure(open: boolean) {
    this.infrastructureOpen.set(open);
    this.request++;
    this.pageSize.set(0);
    this.runs.set(null);
    if (open) this.loadInfrastructure();
  }
  onlineWorkers(pool: any) {
    return pool.workers.filter((w: any) => w.status.endsWith('ONLINE')).length;
  }
  loadInfrastructure() {
    this.api
      .get('infrastructure/server')
      .then((v) => this.server.set(v))
      .catch((e) => this.api.error(e));
    this.api
      .get('infrastructure')
      .then((v) => this.infrastructure.set(v))
      .catch((e) => this.api.error(e));
  }
  ngOnDestroy() {
    this.request++;
    clearInterval(this.timer);
  }
}

@Component({
  selector: 'wcs-workflow-wizard',
  imports: [...UI, RouterLink, MatIcon, ResultView, WorkflowTree, WorkflowGraph],
  templateUrl: './workflow-wizard.html',
})
export class WorkflowWizard {
  inputOptions = signal<Record<string, any[]>>({});
  recipeModels = signal<any[]>([]);
  recipeContextPending = signal(false);
  evaluationOptionsPending = signal(false);
  private evaluationImages: any[] = [];
  private recipeContext = '';
  private contextRequest = 0;
  private explicitModels = new Set<string>();
  private previousModels: Record<string, any> = {};
  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  context = contextFor(this.route);
  router = inject(Router);
  directory = this.route.snapshot.queryParamMap.get('directory') || '';
  catalog = signal<any>(null);
  experiment = signal<any>(null);
  status = signal<any>(null);
  step = signal(0);
  parameters: any = {};
  selected: any;
  plan: any = { nodes: [], edges: [] };
  contextReady = signal(false);
  inspected = signal<any>(null);
  pending = signal(false);
  result = signal<any>(null);
  retry = history.state?.retry;
  back = (v: number) => v - 1;
  next = (v: number) => v + 1;
  constructor() {
    if (!this.directory) {
      this.router.navigate([this.context.home]);
      return;
    }
    this.api
      .get('catalog?context=' + this.context.kind)
      .then((v) => {
        this.catalog.set(v);
        const key = this.route.snapshot.queryParamMap.get('task');
        const target = workflowDefinitions(v.tasks).find((t: any) =>
          this.retry ? t.entrypoint === this.retry.entrypoint : t.key === key,
        );
        if (target) this.select(target);
      })
      .catch((e) => this.api.error(e));
    if (this.directory) this.loadExperiment();
  }
  loadExperiment() {
    if (this.context.kind === 'task') {
      this.api
        .get('tasks/presentation?directory=' + encodeURIComponent(this.directory))
        .then((task) => {
          this.experiment.set(task);
          this.inputOptions.update((options) => ({
            ...options,
            experiment: Object.keys(task.experiments).map((role) => ({ value: role, label: role })),
          }));
          this.initializeParameters();
          this.contextReady.set(true);
        })
        .catch((e) => this.api.error(e));
      return;
    }
    Promise.all([
      this.api.get(this.context.presentation + '?directory=' + encodeURIComponent(this.directory)),
      this.api.get('experiments/status?directory=' + encodeURIComponent(this.directory)),
      this.api.get('workflows/inputs?directory=' + encodeURIComponent(this.directory)),
    ])
      .then(([experiment, status, inputs]) => {
        this.inputOptions.set(inputs.result?.data || {});
        this.experiment.set(experiment);
        this.status.set(status);
        this.initializeParameters();
        this.contextReady.set(true);
      })
      .catch((e) => {
        this.api.error(e);
        this.contextReady.set(true);
      });
  }
  select(t: any) {
    this.inspected.set(t);
    this.selected = t.entrypoint && (t.context || 'experiment') === this.context.kind ? t : null;
    this.plan = workflowPlan(this.selected);
    this.initializeParameters();
    this.loadEvaluationOptions();
  }
  private loadEvaluationOptions() {
    const selected = this.selected;
    this.evaluationOptionsPending.set(false);
    if (!selected?.fields.some((field: any) => field.widget === 'generation_task')) return;
    const images = selected.fields.some((field: any) => field.widget === 'infer_image');
    this.evaluationOptionsPending.set(true);
    this.api.get('tasks/evaluation-inputs?images=' + images)
      .then((reply) => {
        if (selected !== this.selected) return;
        if (reply.exit_code) throw new Error(reply.result.errors[0]?.message);
        this.evaluationImages = reply.result.data.infer_image;
        this.inputOptions.update((options) => ({ ...options, ...reply.result.data }));
        this.initializeParameters();
      })
      .catch((error) => {
        if (selected === this.selected) this.api.error(error);
      })
      .finally(() => {
        if (selected === this.selected) this.evaluationOptionsPending.set(false);
      });
  }
  initializeParameters() {
    if (!this.selected) return;
    this.contextRequest++;
    this.recipeContextPending.set(false);
    if (this.context.kind === 'task') {
      this.inputOptions.update((options) => ({
        ...options,
        recipe: (this.catalog()?.recipes || [])
          .filter((recipe: any) => !recipe.recipe.split('/').includes('definitions'))
          .map((recipe: any) => ({
            ...recipe,
            value: 'experiments/' + recipe.recipe,
            label: this.view.title(recipe),
          })),
      }));
    }
    this.parameters = defaultParameters(
      this.selected.fields,
      this.experiment()?.models || [],
      this.services(),
      this.retry?.entrypoint === this.selected.entrypoint ? this.retry.parameters || {} : {},
      this.inputOptions(),
    );
    this.recipeContext = '';
    this.recipeModels.set([]);
    this.explicitModels.clear();
    this.previousModels = modelValues(this.selected.fields, this.parameters);
    if (this.retry?.entrypoint === this.selected.entrypoint)
      for (const [path, value] of Object.entries(
        modelValues(this.selected.fields, this.retry.parameters || {}),
      ))
        if (value != null) this.explicitModels.add(path);
    this.parametersChanged(this.parameters);
  }
  models() {
    return this.context.kind === 'task' ? this.recipeModels() : this.experiment()?.models || [];
  }
  recipeField(fields: any[], values: any): any {
    for (const field of fields) {
      if (field.widget === 'recipe') return { field, value: values?.[field.key], values };
      if (field.fields) {
        const nested = this.recipeField(field.fields, values?.[field.key]);
        if (nested) return nested;
      }
    }
  }
  parametersChanged(values: any) {
    this.parameters = values;
    if (this.context.kind !== 'task' || !this.selected) return;
    const current = modelValues(this.selected.fields, values);
    for (const [path, value] of Object.entries(current)) {
      if (value !== this.previousModels[path]) {
        if (value == null) this.explicitModels.delete(path);
        else this.explicitModels.add(path);
      }
    }
    this.previousModels = current;
    const source = this.recipeField(this.selected.fields, values);
    if (!source) {
      const generation = this.inputOptions()['generation_task']?.find(
        (option) => option.value === values.generation_task,
      );
      if (generation) {
        const images = this.evaluationImages.filter((image) => image.website === generation.website);
        this.inputOptions.update((options) => ({ ...options, infer_image: images }));
        if ('image' in values && !images.some((image) => image.value === values.image)) {
          this.parameters = { ...values, image: images[0]?.value || '' };
        }
        this.setContextModels(this.catalogModels(generation.models));
      }
      return;
    }
    const bound = this.experiment()?.experiments?.[source.field.experiment_role];
    const identity = bound || source.value || '';
    if (identity === this.recipeContext) return;
    this.recipeContext = identity;
    const request = ++this.contextRequest;
    const apply = (models: any[]) => {
      if (request !== this.contextRequest) return;
      this.setContextModels(models);
      this.recipeContextPending.set(false);
    };
    const recipe = (this.inputOptions()['recipe'] || []).find(
      (option) => option.value === source.value,
    );
    const models = this.catalogModels(recipe?.models || []);
    if (bound) {
      this.recipeContextPending.set(true);
      // A reused environment's frozen selection remains authoritative.
      this.api
        .get('experiments/presentation?directory=' + encodeURIComponent(bound))
        .then((experiment) => {
          if (request !== this.contextRequest) return;
          if (experiment.recipe || experiment.website) {
            const value = experiment.recipe ? 'experiments/' + experiment.recipe : bound + '/experiment.yaml';
            const currentSource = this.recipeField(this.selected.fields, this.parameters);
            currentSource.values[currentSource.field.key] = value;
            this.inputOptions.update((options) => ({
              ...options,
              bound_recipe: [
                {
                  role: source.field.experiment_role,
                  value,
                  label: this.view.title(experiment),
                  bound: true,
                },
              ],
            }));
            apply(experiment.models);
          } else apply(models);
        })
        .catch((error) => {
          if (request === this.contextRequest) this.recipeContextPending.set(false);
          this.api.error(error);
        });
    } else apply(models);
  }
  private catalogModels(names: string[]) {
    return names.map((name) =>
      (this.catalog()?.models || []).find((model: any) => model.value === name),
    ).filter(Boolean);
  }
  private setContextModels(models: any[]) {
    updateModelDefaults(
      this.selected.fields,
      this.parameters,
      this.recipeModels(),
      models,
      this.explicitModels,
    );
    this.previousModels = modelValues(this.selected.fields, this.parameters);
    this.recipeModels.set(models);
    this.parameters = { ...this.parameters };
  }
  services() {
    return (this.status()?.result?.data?.projects || []).flatMap((p: any) =>
      (p.services || []).map((s: any) => ({
        value: p.group + '/' + s.service,
        label: s.service + ' · ' + p.group,
      })),
    );
  }
  canNext() {
    if (
      this.pending() ||
      this.recipeContextPending() ||
      this.evaluationOptionsPending() ||
      !this.directory ||
      !this.selected ||
      !this.contextReady()
    )
      return false;
    if (this.step() === 1) return this.requiredValuesPresent(this.selected.fields, this.parameters);
    return true;
  }
  requiredValuesPresent(fields: any[], values: any): boolean {
    return fields.every((field: any) => {
      const value = values?.[field.key];
      if (field.required && (value == null || value === '')) return false;
      return field.fields && value != null ? this.requiredValuesPresent(field.fields, value) : true;
    });
  }
  async submit() {
    this.pending.set(true);
    try {
      const op = await this.api.send('workflows', {
        context: this.context.kind,
        directory: this.directory,
        entrypoint: this.selected.entrypoint,
        parameters: this.parameters,
      });
      this.api.command.set(this.selected.entrypoint);
      const reply = await this.api.watch(op);
      this.result.set(reply);
      const id = reply.result.data?.run_id;
      if (id)
        await this.router.navigate([this.context.workflows + '/runs', id], {
          queryParams: { directory: this.directory },
        });
    } catch (e) {
      this.api.error(e);
    } finally {
      this.pending.set(false);
    }
  }
}

@Component({
  selector: 'wcs-run',
  imports: [
    ...UI,
    RouterLink,
    Action,
    ResultView,
    Files,
    MatIcon,
    WorkflowGraph,
    SourcePreview,
    WorkflowTree,
    MatDialogModule,
  ],
  templateUrl: './workflow-run.html',
})
export class RunDetail implements OnDestroy {
  private dialog = inject(MatDialog);
  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  context = contextFor(this.route);
  router = inject(Router);
  id = this.route.snapshot.paramMap.get('id') || '';
  run = signal<any>(null);
  catalog = signal<any>(null);
  experiment = signal<any>(null);
  jobs = signal<any>(null);
  tab = signal('workflows.progress');
  directory = signal(this.route.snapshot.queryParamMap.get('directory') || '');
  selected = signal('');
  text = signal('');
  selectedTask = signal<any>(null);
  scope = signal('');
  showTree = signal(false);
  retryingGroups = signal(new Set<string>());
  canRerun = computed(() => {
    const entrypoint = this.data()?.entrypoint;
    return !!entrypoint && !/\/workflows\/(tasks\/multi-judge|pipelines\/judge)\.py:/.test(entrypoint);
  });
  refineRounds = signal<number | null>(1);
  validRefineRounds = computed(() => Number.isSafeInteger(this.refineRounds()) && (this.refineRounds() ?? 0) > 0);
  groupSummary = computed(() => {
    const rows: any[] = this.data()?.parallel_groups || [];
    return {
      total: rows.length,
      completed: rows.filter((row) => row.state_type === 'COMPLETED').length,
      failed: rows.filter((row) => ['FAILED', 'CRASHED'].includes(row.state_type)).length,
      active: rows.some((row) => ['RUNNING', 'PENDING', 'SCHEDULED', 'CANCELLING'].includes(row.state_type)),
    };
  });
  activeScope = computed(
    () => this.scope() || this.data()?.graph?.root || this.data()?.definition?.key || '',
  );
  scopePath = computed(() => {
    const scopes = this.data()?.graph?.scopes || [];
    const path = [];
    let current = scopes.find((s: any) => s.id === this.activeScope());
    while (current) {
      path.unshift(current);
      current = scopes.find((s: any) => s.id === current.parent_id);
    }
    return path;
  });
  scopedGraph = computed(() =>
    runtimeWorkflowGraph(
      this.data()?.graph || { nodes: [], edges: [] },
      this.activeScope(),
      this.data()?.definition,
    ),
  );
  executionTree = computed(() => {
    const graph = this.data()?.graph;
    if (!graph?.root) return [];
    const groups = new Map<string, any[]>();
    for (const node of graph.nodes) {
      if (!groups.has(node.scope_id)) groups.set(node.scope_id, []);
      groups.get(node.scope_id)!.push(node);
    }
    const children = (id: string): any[] =>
      [...(groups.get(id) || [])]
        .sort((a: any, b: any) =>
          (a.created || a.start_time || '').localeCompare(b.created || b.start_time || ''),
        )
        .map((n: any) => ({
          ...n,
          key: n.child_flow_run_id || n.key,
          children: n.child_flow_run_id ? children(n.child_flow_run_id) : [],
        }));
    const root = graph.scopes.find((s: any) => s.id === graph.root);
    return [{ ...root, children: children(root.id) }];
  });
  logs = signal<any>(null);
  logOffset = 0;
  encode = encodeURIComponent;
  state = this.view.state;
  tone = tone;
  taskTitle = this.view.taskTitle;
  private refreshing?: Promise<void>;
  private timer = setInterval(() => {
    if (
      !document.hidden &&
      (!['COMPLETED', 'FAILED', 'CRASHED', 'CANCELLED'].includes(this.data()?.state_type) ||
        this.groupSummary().active || this.retryingGroups().size > 0 ||
        (this.data()?.state_type === 'CANCELLED' && !this.data()?.process_cleanup?.confirmed))
    )
      this.refresh();
  }, 2000);
  constructor() {
    this.api
      .get('catalog?context=' + this.context.kind)
      .then((v) => this.catalog.set(v))
      .catch((e) => this.api.error(e));
    this.refresh();
  }
  data() {
    return this.run()?.result?.data;
  }
  refresh() {
    return (this.refreshing ??= this.loadRun().finally(() => { this.refreshing = undefined; }));
  }
  private async loadRun() {
    try {
      const result = await this.api.get('workflows/' + this.id);
      this.run.set(result);
      const directory = result.result?.data?.directory;
      if (directory) {
        this.directory.set(directory);
        if (!this.experiment())
          this.experiment.set(
            await this.api.get(
              this.context.presentation + '?directory=' + encodeURIComponent(directory),
            ),
          );
      }
      const selected = this.selectedTask();
      if (selected)
        this.selectedTask.set(
          this.data()?.graph?.nodes.find(
            (n: any) => n.task_run_id === (selected.native_task_run_id || selected.task_run_id),
          ) || null,
        );
      if (this.tab() === 'workflows.logs') this.loadLogs();
    } catch (e) {
      this.api.error(e);
    }
  }
  setTab(tab: string) {
    this.tab.set(tab);
    if (tab === 'workflows.jobs' || tab === 'tasks.commands') this.loadJobs();
    if (tab === 'workflows.logs') this.loadLogs();
  }
  enterScope(node: any) {
    this.scope.set(node.child_flow_run_id || node.id);
    this.selectedTask.set(null);
    this.showTree.set(false);
  }
  chooseNode(node: any) {
    if (node.kind === 'flow') this.enterScope(node);
    else {
      this.scope.set(node.scope_id);
      this.selectedTask.set(node);
      this.showTree.set(false);
    }
  }
  loadLogs() {
    this.api
      .get('workflows/' + this.id + '/logs?offset=' + this.logOffset)
      .then((v) => this.logs.set(v))
      .catch((e) => this.api.error(e));
  }
  logText() {
    return (this.logs()?.result?.data?.logs || [])
      .map((v: any) => v.time + ' ' + v.message)
      .join('\n');
  }
  loadJobs() {
    this.api
      .get(
        'jobs?directory=' +
          encodeURIComponent(this.directory()) +
          '&run_id=' +
          this.id +
          '&context=' +
          this.context.kind,
      )
      .then((v) => this.jobs.set(v))
      .catch((e) => this.api.error(e));
  }
  jobStats() {
    const j = this.jobs()?.result?.data?.jobs || [];
    return [
      {
        label: this.i18n.t('workflows.success'),
        count: j.filter((v: any) => v.status === 'ok').length,
      },
      {
        label: this.i18n.t('workflows.failure'),
        count: j.filter((v: any) => v.status === 'error').length,
      },
      {
        label: this.i18n.t('workflows.unconfirmed'),
        count: j.filter((v: any) => !['ok', 'error'].includes(v.status)).length,
      },
    ];
  }
  fileLabel(p: string) {
    const n = p.split('/').pop() || '';
    return (
      (
        {
          'human.log': this.i18n.t('logs.human'),
          'result.json': this.i18n.t('logs.result'),
          'prompt.md': this.i18n.t('logs.prompt'),
          'events.jsonl': this.i18n.t('logs.events'),
        } as any
      )[n] || n
    );
  }
  async inspect(path: string) {
    this.selected.set(path);
    try {
      this.text.set((await this.api.get('text?path=' + encodeURIComponent(path))).content);
    } catch (e) {
      this.api.error(e);
    }
  }
  retry() {
    if (!this.canRerun()) return;
    const d = this.data();
    this.router.navigate([this.context.workflows + '/new'], {
      queryParams: { directory: d?.directory },
      state: { retry: { entrypoint: d?.entrypoint, parameters: d?.parameters } },
    });
  }
  async retryGroup(branch: string) {
    await this.submitGroup(branch, 'retry', {});
  }
  refineGroup(branch: string, name: string, template: TemplateRef<unknown>) {
    if (this.retryingGroups().has(branch)) return;
    this.refineRounds.set(1);
    this.dialog.open(template, { autoFocus: 'first-tabbable', data: name }).afterClosed().subscribe((rounds) => {
      if (typeof rounds === 'number') void this.submitGroup(branch, 'refine', { rounds });
    });
  }
  private async submitGroup(branch: string, action: 'retry' | 'refine', body: { rounds?: number }) {
    if (this.retryingGroups().has(branch)) return;
    this.retryingGroups.update((groups) => new Set([...groups, branch]));
    try {
      await this.api.send('workflows/' + this.id + '/branches/' + branch + '/' + action, body);
      await this.refreshing;
      await this.refresh();
    } catch (error) {
      this.api.error(error);
    } finally {
      this.retryingGroups.update((groups) => new Set([...groups].filter((item) => item !== branch)));
    }
  }
  ngOnDestroy() {
    clearInterval(this.timer);
  }
}
