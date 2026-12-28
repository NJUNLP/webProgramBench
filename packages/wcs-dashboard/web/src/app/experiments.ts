import { I18n } from './i18n';
import { View } from './view';
import { Component, computed, inject, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Api } from './api';
import { UI, Action, ResultView, Files } from './shared';
import { MatIcon } from '@angular/material/icon';
import { ViewportGrid, Pager } from './paging';
import { ModelSelection } from './forms';
import { environment, tone } from './view';

@Component({
  selector: 'wcs-experiments',
  imports: [...UI, RouterLink, MatIcon, ViewportGrid, Pager],
  templateUrl: './experiments-list.html',
})
export class Experiments {
  page = 0;
  pageSize = signal(6);
  get currentPage() {
    return Math.min(
      this.page,
      Math.max(0, Math.ceil(this.filtered().length / this.pageSize()) - 1),
    );
  }
  paged() {
    return this.filtered().slice(
      this.currentPage * this.pageSize(),
      (this.currentPage + 1) * this.pageSize(),
    );
  }
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  inventory = signal<any>(null);
  actual = signal<any>(null);
  query = '';
  filter = this.route.snapshot.queryParamMap.get('state') || 'all';
  environment = environment;
  state = this.view.state;
  tone = tone;
  constructor() {
    this.refresh();
  }
  refresh() {
    this.api
      .get('experiments')
      .then((v) => this.inventory.set(v))
      .catch((e) => this.api.error(e));
    this.api
      .get('resources/actual')
      .then((v) => this.actual.set(v))
      .catch((e) => this.api.error(e));
  }
  filtered() {
    return (this.inventory()?.result?.data?.batches || []).filter((e: any) => {
      const s = environment(e, this.actual());
      const match =
        this.filter === 'all'
          ? s !== 'released'
          : this.filter === 'prepared'
            ? ['prepared', 'stopped'].includes(s)
            : this.filter === 'attention'
              ? ['missing', 'unhealthy', 'partial', 'closing'].includes(s)
              : s === this.filter;
      return (
        match &&
        (this.view.title(e) + ' ' + this.view.subtitle(e))
          .toLowerCase()
          .includes(this.query.toLowerCase())
      );
    });
  }
}

@Component({
  selector: 'wcs-create',
  imports: [...UI, RouterLink, MatIcon, ModelSelection, ResultView, ViewportGrid, Pager],
  templateUrl: './experiment-create.html',
})
export class CreateExperiment {
  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  router = inject(Router);
  reviewModel = '';
  reviewModels() {
    return this.models;
  }
  sitePage = 0;
  siteSize = signal(6);
  siteQuery = '';
  websiteKey = '';
  historyShown = false;
  definitionPages = [0, 0];
  definitionSizes = signal([4, 4]);
  isHistory(recipe: any) {
    return recipe.recipe.split('/').slice(0, -1).includes('definitions');
  }
  keyFor(recipe: any) {
    return recipe.website ? 'website:' + recipe.website : 'recipe:' + recipe.recipe;
  }
  websiteGroups = computed(() => {
    const groups = new Map<string, { key: string; identity: any; definitions: any[] }>();
    for (const recipe of this.catalog()?.recipes || []) {
      const key = this.keyFor(recipe);
      const group = groups.get(key);
      if (group) {
        group.definitions.push(recipe);
        // Prefer the current definition's website label over an old instance's label.
        if (this.isHistory(group.identity) && !this.isHistory(recipe)) group.identity = recipe;
      } else groups.set(key, { key, identity: recipe, definitions: [recipe] });
    }
    return [...groups.values()].sort((a, b) =>
      this.view.title(a.identity).localeCompare(this.view.title(b.identity), this.i18n.localeTag()),
    );
  });
  sites() {
    return this.websiteGroups().filter((site) =>
      (this.view.title(site.identity) + ' ' + (site.identity.website || '') + ' ' + this.view.text(site.identity, 'description'))
        .toLowerCase()
        .includes(this.siteQuery.toLowerCase()),
    );
  }
  website() {
    return this.websiteGroups().find((site) => site.key === this.websiteKey);
  }
  selectWebsite(site: any) {
    if (!this.selected || this.keyFor(this.selected) !== site.key) {
      this.selected = undefined;
      this.historyShown = false;
      this.definitionPages = [0, 0];
    }
    this.websiteKey = site.key;
  }
  sitePurposes(site: any) {
    const current = site.definitions.filter((r: any) => !this.isHistory(r));
    return [...new Set<string>(current.map((r: any) => r.purpose).filter(Boolean))]
      .map((purpose) => this.view.purpose(purpose)).join(this.i18n.t('common.listSeparator'));
  }
  definitions(history = false) {
    return (this.website()?.definitions || []).filter((r: any) => this.isHistory(r) === history);
  }
  definitionPage(history: boolean) {
    const index = Number(history);
    return Math.min(this.definitionPages[index], Math.max(0,
      Math.ceil(this.definitions(history).length / this.definitionSizes()[index]) - 1));
  }
  pagedDefinitions(history: boolean) {
    const size = this.definitionSizes()[Number(history)];
    const page = this.definitionPage(history);
    return this.definitions(history).slice(page * size, (page + 1) * size);
  }
  sizeDefinitions(history: boolean, size: number) {
    this.definitionSizes.update((sizes) => sizes.map((value, i) => i === Number(history) ? size : value));
  }
  definitionSummary(recipe: any) {
    const models = recipe.models || [];
    return [recipe.note, recipe.harness, ...models].filter(Boolean).join(' · ');
  }
  purposeIcon(purpose: string) {
    return ({ adapt: 'tune', generate: 'science', infer: 'psychology', judge: 'fact_check' } as Record<string, string>)[purpose] || 'description';
  }
  previous() {
    if (this.step() === 0) this.websiteKey = '';
    else this.step.update(this.back);
  }
  get currentSitePage() {
    return Math.min(
      this.sitePage,
      Math.max(0, Math.ceil(this.sites().length / this.siteSize()) - 1),
    );
  }
  pagedSites() {
    return this.sites().slice(
      this.currentSitePage * this.siteSize(),
      (this.currentSitePage + 1) * this.siteSize(),
    );
  }
  catalog = signal<any>(null);
  step = signal(0);
  selected: any;
  purpose = 'generate';
  purposes = ['adapt', 'generate', 'infer', 'judge'];
  note = '';
  models: string[] = [];
  variables: any = {};
  configureModels = true;
  start = true;
  pending = signal(false);
  result = signal<any>(null);
  copy = this.route.snapshot.queryParamMap.get('copy');
  taskDirectory = this.route.snapshot.queryParamMap.get('task_directory');
  taskRole = '';
  back = (v: number) => v - 1;
  next = (v: number) => v + 1;
  constructor() {
    this.api
      .get('catalog')
      .then(async (v) => {
        if (this.copy) {
          const p = await this.api.get(
            'experiments/presentation?directory=' + encodeURIComponent(this.copy),
          );
          const s = v.recipes.find((s: any) => s.recipe === p.recipe);
          if (s) this.select(s);
          this.purpose = p.purpose || 'generate';
          this.note = p.note
            ? this.i18n.t('experiments.modifiedNoteWithOriginal', { note: p.note })
            : this.i18n.t('experiments.modifiedNote');
          this.models = [...p.model_refs];
          this.variables = p.variables;
          this.configureModels = this.models.length > 0;
        }
        // Publish readiness after the optional async copy has populated the plain form fields.
        this.catalog.set(v);
      })
      .catch((e) => this.api.error(e));
  }
  select(s: any) {
    if (this.selected?.recipe === s.recipe) return;
    this.websiteKey = this.keyFor(s);
    if (this.isHistory(s)) this.historyShown = true;
    this.selected = s;
    this.purpose = s.purpose || 'generate';
    if (this.taskDirectory && !this.taskRole) this.taskRole = this.purpose;
    this.models = [...(s.models || [])];
    this.variables = structuredClone(s.variables || {});
    this.configureModels = this.models.length > 0;
  }
  canNext() {
    return (
      !!this.selected &&
      (!this.taskDirectory || !!this.taskRole.trim()) &&
      (this.step() !== 0 || !!this.website()) &&
      !this.pending() &&
      (this.step() !== 2 || !this.configureModels || this.models.length > 0)
    );
  }
  modelNames() {
    return (
      this.models.join(this.i18n.t('common.listSeparator')) || this.i18n.t('experiments.noModels')
    );
  }
  phase() {
    return (
      (
        Object.values(this.api.progress())
          .filter((p: any) =>
            [
              'creation.check',
              'creation.assemble',
              'creation.render',
              'creation.up',
              'creation.complete',
            ].includes(p.phase),
          )
          .at(-1) as any
      )?.phase || 'creation.preparing'
    );
  }
  async create() {
    this.pending.set(true);
    this.result.set(null);
    try {
      const op = await this.api.send('experiments/create', {
        recipe: this.selected.recipe,
        purpose: this.purpose,
        note: this.note,
        models: this.configureModels ? this.models : [],
        variables: this.variables,
        start: this.start,
        from_directory: this.copy,
        task_directory: this.taskDirectory,
        task_role: this.taskDirectory ? this.taskRole.trim() : null,
      });
      this.api.command.set(this.selected.title);
      this.api.progress.set({});
      const reply = await this.api.watch(op);
      this.result.set(reply);
      if (reply.exit_code === 0)
        await this.router.navigate([this.taskDirectory ? '/tasks/detail' : '/experiments/detail'], {
          queryParams: { directory: this.taskDirectory || reply.result.data.directory },
        });
    } catch (e) {
      this.api.error(e);
    } finally {
      this.pending.set(false);
    }
  }
}

const serviceLabels: Record<string, string> = {
  ground: 'services.ground',
  website: 'services.website',
  postgres: 'services.database',
  db: 'services.database',
  coredns: 'services.coredns',
  vnc: 'services.vnc',
  serena: 'services.serena',
  front: 'services.front',
  admin: 'services.admin',
  smtp: 'services.smtp',
  imap: 'services.imap',
  redis: 'services.redis',
  webmail: 'services.webmail',
  antivirus: 'services.antivirus',
  antispam: 'services.antispam',
};
@Component({
  selector: 'wcs-experiment',
  imports: [...UI, RouterLink, Action, ResultView, Files, MatIcon, ViewportGrid, Pager],
  templateUrl: './experiment-detail.html',
})
export class Experiment {
  artifacts = signal<any>(null);
  selectedEvaluation = '';
  evaluations() { return this.artifacts()?.result?.data?.evaluations || []; }
  evaluation() { return this.evaluations().find((item: any) => item.flow_run_id === this.selectedEvaluation) || this.evaluations().at(-1); }
  dependencies() { return this.status()?.result?.data?.dependencies || []; }
  consumers() { return [...new Set<string>((this.status()?.result?.data?.consumers || []).map((item: any) => item.workspace))]; }
  artifactState(item: any) { return (item?.state || 'unknown').toUpperCase(); }

  i18n = inject(I18n);
  view = inject(View);
  api = inject(Api);
  route = inject(ActivatedRoute);
  directory = this.route.snapshot.queryParamMap.get('directory') || '';
  info = signal<any>(null);
  status = signal<any>(null);
  tab = signal('experiments.overview');
  filesOpened = false;
  setTab(value: string) {
    this.tab.set(value);
    if (value === 'experiments.files') this.filesOpened = true;
  }
  displays = signal<any[]>([]);
  openingDesktop = signal(false);
  async openDesktop(display: { url: string; selector: string }) {
    // Reserve the tab during the click; awaiting a request first triggers popup blocking.
    const tab = window.open('about:blank', '_blank');
    if (!tab) {
      this.api.error({ messageKey: 'errors.desktopPopupBlocked' });
      return;
    }
    tab.opener = null;
    tab.document.title = this.i18n.t('experiments.openingDesktop');
    this.api.command.set(this.i18n.t('experiments.openDesktop'));
    this.api.last.set(null);
    this.api.log.set('');
    this.api.progress.set({});
    this.openingDesktop.set(true);
    try {
      const result = await this.api.watch(await this.api.send('experiments/desktop', {
        directory: this.directory, display: display.selector,
      }));
      if (result.exit_code) {
        tab.close();
        this.api.showLog.set(true);
        this.api.error({ messageKey: 'errors.desktopOpenFailed' });
      } else if (!tab.closed) {
        tab.location.replace(display.url);
      }
    } catch (error) {
      tab.close();
      this.api.error(error);
    } finally {
      this.openingDesktop.set(false);
    }
  }
  group = '';
  servicePage = 0;
  serviceSize = signal(4);
  selectedModel = '';
  showLocation = false;
  configExpanded = false;
  tool = 'exec';
  argumentPage = 0;
  argumentSize = signal(4);
  projects() {
    return this.status()?.result?.data?.projects || [];
  }
  selectedProject() {
    return this.projects().find((p: any) => p.group === this.group) || this.projects()[0];
  }
  projectServices() {
    return this.selectedProject()?.services || [];
  }
  get currentServicePage() {
    return Math.min(
      this.servicePage,
      Math.max(0, Math.ceil(this.projectServices().length / this.serviceSize()) - 1),
    );
  }
  pagedServices() {
    return this.projectServices().slice(
      this.currentServicePage * this.serviceSize(),
      (this.currentServicePage + 1) * this.serviceSize(),
    );
  }
  models() {
    return this.info()?.models || [];
  }
  model() {
    return this.models().find((m: any) => m.value === this.selectedModel) || this.models()[0];
  }
  get currentArgumentPage() {
    return Math.min(
      this.argumentPage,
      Math.max(0, Math.ceil(this.argv.length / this.argumentSize()) - 1),
    );
  }
  pagedArguments() {
    return this.argv
      .map((value, index) => ({ value, index }))
      .slice(
        this.currentArgumentPage * this.argumentSize(),
        (this.currentArgumentPage + 1) * this.argumentSize(),
      );
  }
  addArgument() {
    this.argv.push('');
    this.argumentPage = Math.floor((this.argv.length - 1) / this.argumentSize());
  }

  state = this.view.state;
  tone = tone;
  service = 'ground/ground';
  shell = true;
  command = '';
  argv = ['pwd'];
  hostPath = '';
  remotePath = '';
  constructor() {
    this.refresh();
    this.api
      .get('experiments/presentation?directory=' + encodeURIComponent(this.directory))
      .then((v) => this.info.set(v))
      .catch((e) => this.api.error(e));
  }
  refresh() {
    this.api.get('experiments/artifacts?directory=' + encodeURIComponent(this.directory))
      .then(value => this.artifacts.set(value)).catch(error => this.api.error(error));
    this.api
      .get('experiments/status?directory=' + encodeURIComponent(this.directory))
      .then((v) => this.status.set(v))
      .catch((e) => this.api.error(e));
    this.api
      .get('resources/actual')
      .then((v) => {
        this.displays.set(
          (v.result?.data?.containers || [])
            .filter((c: any) => c.workspace === this.directory && c.service === 'vnc')
            .flatMap((c: any) =>
              (c.ports || [])
                .filter((p: any) => p.container_port === 6080)
                .map((p: any) => ({
                  selector: c.project + '/' + c.service,
                  url:
                    location.protocol + '//' + location.hostname + ':' + p.host_port + '/vnc.html?autoconnect=true&resize=scale',
                })),
            ),
        );
      })
      .catch((e) => this.api.error(e));
  }
  environment() {
    if (!this.status()) return 'loading';
    const s = this.status()?.result?.data;
    if (!s) return 'unknown';
    if (s.reservation_state === 'released') return 'released';
    if (s.reservation_state === 'closing') return 'closing';
    const services = (s.projects || []).flatMap((p: any) => p.services || []);
    if (!services.length) return 'unknown';
    if (services.some((s: any) => s.health === 'unhealthy')) return 'unhealthy';
    if (services.every((s: any) => !s.container_id)) return 'prepared';
    if (services.every((s: any) => s.state === 'running' || s.completed) &&
        services.some((s: any) => s.state === 'running')) return 'running';
    if (services.every((s: any) => ['exited', 'created'].includes(s.state))) return 'stopped';
    return 'partial';
  }
  serviceName(name: string) {
    return serviceLabels[name] ? this.i18n.t(serviceLabels[name]) : name;
  }
  groupName(group: string) {
    return (
      (
        {
          ground: this.i18n.t('groups.ground'),
          infra: this.i18n.t('groups.infra'),
          website: this.i18n.t('groups.website'),
          mail: this.i18n.t('groups.mail'),
          analysis: this.i18n.t('services.serena'),
          display: this.i18n.t('groups.display'),
        } as any
      )[group] || group
    );
  }
  runningCount(p: any) {
    return p.services.filter((s: any) => s.state === 'running').length;
  }
  componentState(p: any) {
    const s = p.services;
    if (s.every((v: any) => !v.container_id)) return 'prepared';
    if (s.some((v: any) => v.health === 'unhealthy')) return 'unhealthy';
    if (s.every((v: any) => v.state === 'running' || v.completed) &&
        s.some((v: any) => v.state === 'running')) return 'running';
    if (s.every((v: any) => ['exited', 'created'].includes(v.state))) return 'stopped';
    return 'partial';
  }
  services() {
    return (this.status()?.result?.data?.projects || []).flatMap((p: any) =>
      (p.services || []).map((s: any) => ({
        value: p.group + '/' + s.service,
        label: this.serviceName(s.service) + ' · ' + p.group,
      })),
    );
  }
  async execute() {
    try {
      await this.api.action('wcs-exp', [
        'exec',
        this.directory,
        this.service,
        '--',
        ...(this.shell ? ['sh', '-c', this.command] : this.argv),
      ]);
    } catch (e) {
      this.api.error(e);
    }
  }
}
