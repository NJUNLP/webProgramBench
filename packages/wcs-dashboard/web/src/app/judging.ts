import {
  ChangeDetectionStrategy, Component, DestroyRef, TemplateRef, computed, inject, signal,
} from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { MatDialog, MatDialogModule, MatDialogRef } from '@angular/material/dialog';
import { MatIcon } from '@angular/material/icon';
import { MatMenuModule } from '@angular/material/menu';
import { MatTooltip } from '@angular/material/tooltip';
import { firstValueFrom } from 'rxjs';
import { Api, Reply } from './api';
import { Pager, ViewportGrid } from './paging';
import { UI } from './shared';
import { View, tone } from './view';

interface Runner {
  value: string;
  label: string;
  website: string;
  image_id: string;
  default_model: string | null;
  reference: boolean;
}
interface Model {
  value: string;
  label: string;
  provider: string;
}
interface Publication {
  experiment: string;
  package: string;
  identity: string;
  published_at: string;
}
interface PublishedExperiment {
  experiment: string;
  versions: Publication[];
}
interface Image {
  value: string;
  label: string;
  website: string;
  model: string | null;
  harness: string | null;
}
interface Score {
  score: number | null;
  perfect: number;
  total: number;
}
interface Group {
  role: string;
  publication: string | null;
  state: string;
  removing: boolean;
  progress: { completed: number; total: number } | null;
  score: Score | null;
  provisional: boolean;
}
interface Run {
  id: string;
  target: 'golden' | 'infer';
  generation: string;
  runner_image: string | null;
  website: string;
  state: string;
  native_state: string;
  created: string;
  model: string | null;
  source_model: string | null;
  harness: string | null;
  image: string | null;
  image_label: string | null;
  groups: { total: number; completed: number; failed: number };
  score: Score | null;
  report: string | null;
}

type Filter = 'all' | 'active' | 'completed' | 'attention';
const ACTIVE = ['RUNNING', 'SCHEDULED', 'PENDING', 'CANCELLING', 'PAUSED'];
const FILTERS: { key: Filter; icon: string }[] = [
  { key: 'all', icon: 'view_list' },
  { key: 'active', icon: 'pending' },
  { key: 'completed', icon: 'check_circle' },
  { key: 'attention', icon: 'error_outline' },
];

function category(run: Run): Filter {
  if (run.state === 'COMPLETED') return 'completed';
  return ACTIVE.includes(run.state) ? 'active' : 'attention';
}

@Component({
  selector: 'wcs-judging',
  imports: [...UI, RouterLink, MatIcon, MatDialogModule, MatMenuModule, MatTooltip, Pager, ViewportGrid],
  templateUrl: './judging.html',
  styleUrl: './judging.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Judging {
  private api = inject(Api);
  private dialog = inject(MatDialog);
  private route = inject(ActivatedRoute);
  private destroyed = inject(DestroyRef);
  readonly view = inject(View);
  readonly tone = tone;
  readonly directory = this.route.snapshot.queryParamMap.get('directory') || '';
  private readonly endpoint = 'tasks/judging';
  private readonly context = '?directory=' + encodeURIComponent(this.directory);
  private publicationRequest = 0;
  private groupRequest = 0;
  private capacityRevision = 0;

  readonly task = signal('');
  readonly runs = signal<Run[]>([]);
  readonly limit = signal<number | null>(null);
  readonly limitDraft = signal<number | null>(null);
  readonly reserved = signal(0);
  readonly savingLimit = signal(false);
  readonly limitChanged = computed(() => {
    const draft = this.limitDraft();
    return draft !== null && Number.isSafeInteger(draft) && draft >= 1 && draft !== this.limit();
  });
  readonly loading = signal(true);
  readonly failed = signal(false);
  readonly query = signal('');
  readonly filter = signal<Filter>('all');
  readonly filters = FILTERS;
  readonly size = signal(1);
  readonly page = signal(0);
  readonly counts = computed(() => {
    const counts = { all: 0, active: 0, completed: 0, attention: 0 };
    for (const run of this.runs()) {
      counts.all += 1;
      counts[category(run)] += 1;
    }
    return counts;
  });
  readonly filtered = computed(() => {
    const query = this.query().trim().toLowerCase();
    const filter = this.filter();
    return this.runs().filter((run) =>
      (filter === 'all' || category(run) === filter) &&
      [run.website, run.generation, run.runner_image, run.source_model, run.harness, run.image, run.model]
        .join(' ').toLowerCase().includes(query),
    );
  });
  readonly current = computed(() =>
    Math.min(this.page(), Math.max(0, Math.ceil(this.filtered().length / this.size()) - 1)),
  );
  readonly visible = computed(() =>
    this.filtered().slice(this.current() * this.size(), (this.current() + 1) * this.size()),
  );
  readonly activeRun = signal<string | null>(null);
  readonly focused = computed(() => this.runs().find((run) => run.id === this.activeRun()));
  readonly groups = signal<Group[]>([]);
  readonly selected = signal(new Set<string>());
  readonly allSelected = computed(() => this.groups().length > 0 && this.selected().size === this.groups().length);
  readonly groupsLoading = signal(false);
  readonly groupsFailed = signal(false);
  readonly canDelete = signal(false);
  readonly deleting = signal(false);
  readonly groupPage = signal(0);
  readonly groupSize = signal(1);
  readonly groupIndex = computed(() =>
    Math.min(this.groupPage(), Math.max(0, Math.ceil(this.groups().length / this.groupSize()) - 1)),
  );
  readonly visibleGroups = computed(() => {
    const start = this.groupIndex() * this.groupSize();
    return this.groups().slice(start, start + this.groupSize());
  });

  readonly runners = signal<Runner[]>([]);
  readonly runner = signal<Runner | null>(null);
  readonly publications = signal<PublishedExperiment[]>([]);
  readonly chosenPackages = signal<string[]>([]);
  readonly selectedPackages = computed(() => this.publications()
    .flatMap((group) => group.versions.filter((version) => this.chosenPackages().includes(version.package))));
  readonly images = signal<Image[]>([]);
  readonly models = signal<Model[]>([]);
  readonly chosen = signal<string[]>([]);
  readonly reference = signal(false);
  readonly model = signal('');
  readonly step = signal(0);
  readonly loadingOptions = signal(false);
  readonly loadingPublications = signal(false);
  readonly submitting = signal(false);
  readonly submitted = signal<{ accepted: number; errors: { label: string; message: string }[] } | null>(null);
  readonly cancelling = signal<string | null>(null);
  readonly compatible = computed(() => this.images().filter((image) => image.website === this.runner()?.website));
  readonly imageValues = computed(() => this.compatible().map((image) => image.value));
  readonly targets = computed(() => this.compatible().filter((image) => this.chosen().includes(image.value)));

  constructor() {
    void this.refresh();
    const timer = setInterval(() => {
      if (document.hidden) return;
      if (this.counts().active) void this.refresh();
      if (this.activeRun() && (this.counts().active || this.groups().some((group) => ACTIVE.includes(group.state))
          || this.deleting() || this.groupsFailed()))
        void this.refreshGroups();
    }, 4000);
    this.destroyed.onDestroy(() => clearInterval(timer));
  }

  private data(reply: Reply) {
    if (reply.exit_code) throw new Error(reply.result.errors[0]?.message);
    return reply.result.data;
  }

  async refresh(showError = false) {
    if (this.loading() && this.task()) return;
    this.loading.set(true);
    const capacityRevision = this.capacityRevision;
    try {
      const data = this.data(await this.api.get(this.endpoint + this.context));
      this.task.set(data.task);
      this.runs.set(data.runs);
      if (!this.savingLimit() && capacityRevision === this.capacityRevision) {
        if (this.limitDraft() === this.limit()) this.limitDraft.set(data.limit);
        this.limit.set(data.limit);
        this.reserved.set(data.reserved);
      }
      this.failed.set(false);
    } catch (error) {
      this.failed.set(true);
      if (showError) this.api.error(error);
    } finally {
      this.loading.set(false);
    }
  }

  async updateCapacity() {
    if (!this.limitChanged() || this.savingLimit()) return;
    this.capacityRevision++;
    this.savingLimit.set(true);
    try {
      const data = await this.api.send(this.endpoint + '/capacity', {
        directory: this.directory, limit: this.limitDraft(),
      }, 'PUT');
      this.limit.set(data.limit);
      this.limitDraft.set(data.limit);
      this.reserved.set(data.reserved);
    } catch (error) {
      this.api.error(error);
    } finally {
      this.savingLimit.set(false);
    }
  }

  title(run: Run) {
    return run.target === 'golden' ? this.api.i18n.t('judging.reference') : run.source_model || this.imageName(run);
  }

  openRun(run: Run | null) {
    if (run?.id === this.activeRun() || this.deleting()) return;
    this.groupRequest++;
    this.activeRun.set(run?.id ?? null);
    this.groups.set([]);
    this.selected.set(new Set());
    this.groupPage.set(0);
    this.canDelete.set(false);
    this.groupsFailed.set(false);
    this.groupsLoading.set(false);
    if (run) void this.refreshGroups();
  }

  async refreshGroups() {
    const id = this.activeRun();
    if (!id || this.groupsLoading()) return;
    const request = ++this.groupRequest;
    this.groupsLoading.set(true);
    try {
      const details = this.data(await this.api.get(`${this.endpoint}/${id}/groups${this.context}`));
      if (request !== this.groupRequest) return;
      this.groups.set(details.groups);
      this.canDelete.set(details.can_delete);
      this.selected.update((roles) => new Set(this.groups().map((group) => group.role).filter((role) => roles.has(role))));
      this.groupsFailed.set(false);
    } catch {
      if (request === this.groupRequest) this.groupsFailed.set(true);
    } finally {
      if (request === this.groupRequest) this.groupsLoading.set(false);
    }
  }

  select(roles: string[], checked: boolean) {
    const selection = new Set(this.selected());
    for (const role of roles) {
      if (checked) selection.add(role);
      else selection.delete(role);
    }
    this.selected.set(selection);
  }

  selectAll(checked: boolean) {
    this.select(this.groups().map((group) => group.role), checked);
  }

  async deleteSelected(template: TemplateRef<unknown>) {
    const id = this.activeRun();
    const roles = [...this.selected()];
    if (!id || !roles.length || !this.canDelete() || this.deleting()) return;
    const confirmed = await firstValueFrom(this.dialog.open(template, { data: roles.length }).afterClosed());
    if (!confirmed) return;
    this.deleting.set(true);
    try {
      const result = await this.api.send(`${this.endpoint}/${id}/groups`, { directory: this.directory, roles }, 'DELETE');
      this.select(result.deleted, false);
      if (result.errors.length) {
        this.api.error(result.errors.map((item: { role: string; message: string }) => `${item.role} · ${item.message}`).join('\n'));
      }
    } catch (error) {
      this.api.error(error);
    } finally {
      this.groupRequest++;
      this.groupsLoading.set(false);
      this.deleting.set(false);
      await Promise.all([this.refresh(), this.refreshGroups()]);
    }
  }

  setFilter(filter: Filter) {
    this.filter.set(filter);
    this.page.set(0);
  }

  async open(template: TemplateRef<unknown>) {
    this.step.set(0);
    void this.selectRunner(null);
    this.loadingOptions.set(true);
    const dialog = this.dialog.open(template, {
      width: '1160px', maxWidth: 'calc(100vw - 24px)', maxHeight: 'calc(100dvh - 24px)',
    });
    try {
      const data = this.data(await this.api.get(this.endpoint + '/options' + this.context));
      this.runners.set(data.runners);
      this.images.set(data.images);
      this.models.set(data.models);
    } catch (error) {
      dialog.close();
      this.api.error(error);
    } finally {
      this.loadingOptions.set(false);
    }
  }

  async selectRunner(runner: Runner | null) {
    const request = ++this.publicationRequest;
    this.runner.set(runner);
    this.publications.set([]);
    this.chosenPackages.set([]);
    this.chosen.set([]);
    this.reference.set(false);
    this.model.set(runner?.default_model ?? '');
    this.loadingPublications.set(!!runner);
    if (!runner) return;
    try {
      const data: PublishedExperiment[] = this.data(await this.api.get(
        this.endpoint + '/publications' + this.context + '&runner_image=' + encodeURIComponent(runner.value) +
          '&runner_image_id=' + encodeURIComponent(runner.image_id),
      ));
      if (request === this.publicationRequest) {
        this.publications.set(data);
        this.chosenPackages.set(data.map((group) => group.versions[0].package));
      }
    } catch (error) {
      if (request === this.publicationRequest) this.api.error(error);
    } finally {
      if (request === this.publicationRequest) this.loadingPublications.set(false);
    }
  }

  selectPublication(version: Publication, checked: boolean) {
    const others = this.selectedPackages()
      .filter((item) => item.experiment !== version.experiment)
      .map((item) => item.package);
    this.chosenPackages.set(checked ? [...others, version.package] : others);
  }

  selectImage(image: Image, checked: boolean) {
    this.chosen.update((chosen) =>
      checked ? [...chosen, image.value] : chosen.filter((value) => value !== image.value),
    );
  }

  async submit(dialog: MatDialogRef<unknown>) {
    const runner = this.runner();
    const publications = this.selectedPackages().map(({ package: path, identity }) => ({ package: path, identity }));
    if (!runner || !publications.length || this.submitting()) return;
    const targets: (Image | null)[] = [...this.targets()];
    if (this.reference()) targets.push(null);
    if (!targets.length) return;
    const model = this.model() || null;
    this.submitting.set(true);
    dialog.disableClose = true;
    const summary = { accepted: 0, errors: [] as { label: string; message: string }[] };
    try {
      for (const image of targets) {
        try {
          const operation = await this.api.send(this.endpoint, {
            directory: this.directory, runner_image: runner.value, runner_image_id: runner.image_id,
            publications, image: image?.value ?? null, model,
          });
          this.data(await this.api.watch(operation));
          summary.accepted += 1;
        } catch (error) {
          summary.errors.push({
            label: image?.label ?? this.api.i18n.t('judging.reference'),
            message: String(error),
          });
        }
      }
      this.submitted.set(summary);
      this.query.set('');
      this.setFilter('all');
      dialog.close();
      await this.refresh(true);
    } finally {
      this.submitting.set(false);
      dialog.disableClose = false;
    }
  }

  canCancel(run: Run) {
    return ACTIVE.includes(run.native_state) && run.native_state !== 'CANCELLING';
  }

  async cancel(run: Run) {
    if (this.cancelling()) return;
    this.cancelling.set(run.id);
    try {
      this.data(await this.api.action('wcs-exp', ['workflow', 'cancel', run.id]));
      await this.refresh(true);
    } catch (error) {
      this.api.error(error);
    } finally {
      this.cancelling.set(null);
    }
  }

  imageName(run: Run) {
    return run.image_label ?? run.image?.split('/').at(-1)?.replace(/:latest$/, '') ?? '';
  }

  download(path: string) {
    return '/api/download?path=' + encodeURIComponent(path);
  }
}
