import {
  AfterViewInit, ChangeDetectionStrategy, Component, Directive, DestroyRef, ElementRef,
  EventEmitter, Input, OnChanges, OnDestroy, Output, SimpleChanges, ViewChild, effect, inject, signal,
} from '@angular/core';
import { Vflow, VflowComponent, HtmlTemplateNode, TemplateGroupNode, Edge } from 'ngx-vflow';
import { UI } from './shared';
import { View, tone } from './view';
import { MatIcon } from '@angular/material/icon';
import { MatTooltip } from '@angular/material/tooltip';
import { Api } from './api';
import { Parameters } from './forms';
import { I18n } from './i18n';
import { WorkflowTasks } from './workflow-tasks';
import { projectWorkflowPlan } from './workflow-plan';
import { layoutWorkflowGroups, worldPoint } from './workflow-layout';

function roundedRectPath(x: number, y: number, width: number, height: number, radius: number) {
  const right = x + width, bottom = y + height;
  return `M ${x + radius} ${y} H ${right - radius} Q ${right} ${y} ${right} ${y + radius}
    V ${bottom - radius} Q ${right} ${bottom} ${right - radius} ${bottom}
    H ${x + radius} Q ${x} ${bottom} ${x} ${bottom - radius}
    V ${y + radius} Q ${x} ${y} ${x + radius} ${y} Z`;
}

@Directive({ selector: '[wcsMeasureNode]' })
class MeasureNode implements AfterViewInit, OnDestroy {
  @Input({ required: true }) wcsMeasureNode!: HtmlTemplateNode;
  @Output() measured = new EventEmitter<string>();
  private element = inject<ElementRef<HTMLElement>>(ElementRef);
  private previous = 0;
  private observer = new ResizeObserver(() => {
    const height = this.element.nativeElement.offsetHeight;
    // Vflow may update the same height signal before this observer runs.
    // Track DOM measurements independently so its update still lays out siblings.
    if (height && height !== this.previous) {
      this.previous = height;
      this.wcsMeasureNode.height!.set(height);
      this.measured.emit(this.wcsMeasureNode.id);
    }
  });
  ngAfterViewInit() { this.observer.observe(this.element.nativeElement); }
  ngOnDestroy() { this.observer.disconnect(); }
}

@Directive({ selector: '[wcsMeasureGroupHeader]' })
class MeasureGroupHeader implements AfterViewInit, OnDestroy {
  @Input({ required: true }) wcsMeasureGroupHeader!: string;
  @Output() measured = new EventEmitter<{id: string; height: number}>();
  private element = inject<ElementRef<HTMLElement>>(ElementRef);
  private previous = 0;
  private observer = new ResizeObserver(() => {
    const height = this.element.nativeElement.offsetHeight;
    if (height && height !== this.previous) {
      this.previous = height;
      this.measured.emit({ id: this.wcsMeasureGroupHeader, height });
    }
  });
  ngAfterViewInit() { this.observer.observe(this.element.nativeElement); }
  ngOnDestroy() { this.observer.disconnect(); }
}

@Component({
  selector: 'wcs-workflow-graph',
  imports: [...Vflow, ...UI, MatIcon, MatTooltip, Parameters, MeasureNode, MeasureGroupHeader, WorkflowTasks],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(document:fullscreenchange)': 'onFullscreenChange()' },
  template: `
    <div class="graph-toolbar">
      <span>{{ 'workflows.workflowCount' | translate: { count: flowCount() } }}</span>
      <span class="spacer"></span>
      @if (mode !== 'runtime') {
        <mat-form-field class="graph-node-picker">
          <mat-label>{{ 'workflows.chooseNode' | translate }}</mat-label>
          <mat-select [ngModel]="focused()" (selectionChange)="focus($event.value)">
            @for (node of planNodes(); track node.key) {
              <mat-option [value]="node.key">{{ view.text(node) }}{{ nodeContext(node) ? ' · ' + nodeContext(node) : '' }} · {{ 'workflows.flow' | translate }}</mat-option>
            }
          </mat-select>
        </mat-form-field>
      }
      <button mat-icon-button [attr.aria-label]="'workflows.zoomOut' | translate" (click)="zoom(0.8)"><mat-icon>remove</mat-icon></button>
      <button mat-button (click)="fit()">{{ 'workflows.fitGraph' | translate }}</button>
      @if (mode !== 'runtime') { <button mat-button (click)="arrange()">{{ 'workflows.arrange' | translate }}</button> }
      <button mat-icon-button [attr.aria-label]="'workflows.zoomIn' | translate" (click)="zoom(1.25)"><mat-icon>add</mat-icon></button>
      <button mat-icon-button [attr.aria-label]="(fullscreen() ? 'workflows.exitFullscreen' : 'workflows.enterFullscreen') | translate"
        [matTooltip]="(fullscreen() ? 'workflows.exitFullscreen' : 'workflows.enterFullscreen') | translate"
        [attr.aria-pressed]="fullscreen()" (click)="toggleFullscreen()">
        <mat-icon>{{ fullscreen() ? 'fullscreen_exit' : 'fullscreen' }}</mat-icon>
      </button>
    </div>
    <vflow view="auto" [minZoom]="0.01" [nodes]="nodes()" [edges]="edges()"
      [optimization]="mode === 'runtime' && !hasParallelRegion() ? runtimeOptimization : optimization" [background]="background"
      (pointerdown)="keepViewport()" (wheel)="keepViewport()">
      <ng-template let-ctx groupNode>
        @let body = groupBody(ctx.node.id, ctx.width(), ctx.height());
        <svg:g class="workflow-group" [attr.data-group-id]="ctx.node.id" [attr.data-state]="ctx.data().state_type"
          [attr.data-parallel-region]="ctx.data().parallel_region ? '' : null">
          <svg:path class="workflow-group-surface" fill-rule="evenodd"
            [attr.d]="groupSurface(ctx.width(), ctx.height(), body)" />
          <svg:rect class="workflow-group-frame" [attr.width]="ctx.width()" [attr.height]="ctx.height()" rx="20" />
          <svg:rect class="workflow-group-body" [attr.x]="body.x" [attr.y]="body.y"
            [attr.width]="body.width" [attr.height]="body.height" rx="12" />
          <svg:foreignObject x="16" y="12" [attr.width]="ctx.width() - 32" [attr.height]="headerHeight(ctx.node.id)">
            <div class="workflow-group-header" [wcsMeasureGroupHeader]="ctx.node.id"
              (measured)="onHeaderMeasured($event)" [attr.data-node-key]="ctx.node.id">
              <header class="parameter-node-header" dragHandle>
                <mat-icon>{{ ctx.data().icon || 'account_tree' }}</mat-icon>
                <div><h3>{{ view.text(ctx.data()) }}</h3>
                  @if (ctx.data().parallel_region) {
                    <small>{{ 'workflows.parallelBranches' | translate: {count: ctx.data().branch_count} }}</small>
                  } @else if (mode === 'runtime') {
                    <span class="badge" [attr.data-tone]="tone(ctx.data().state_type)">{{ view.state(ctx.data().state_type) }}</span>
                  } @else if (ctx.data().parallel_branch) {
                    <small>{{ 'workflows.parallelRegion' | translate }}</small>
                  }
                </div>
                <button mat-icon-button [attr.aria-label]="'workflows.focusNode' | translate: {name: view.text(ctx.data())}"
                  (pointerdown)="$event.stopPropagation()" (click)="focus(ctx.node.id)"><mat-icon>center_focus_strong</mat-icon></button>
              </header>
              @if (ctx.data().retry_branch_id) {
                <button mat-stroked-button type="button" [disabled]="retrying.has(ctx.data().retry_branch_id)"
                  (pointerdown)="$event.stopPropagation()"
                  (click)="$event.stopPropagation(); retryGroup.emit(ctx.data().retry_branch_id)">
                  <mat-icon>refresh</mat-icon>{{ 'workflows.retryGroup' | translate }}
                </button>
              }
              @if (ctx.data().refine_branch_id; as branch) {
                <button mat-stroked-button type="button" [disabled]="retrying.has(branch)"
                  (pointerdown)="$event.stopPropagation()"
                  (click)="$event.stopPropagation(); refineGroup.emit({id: branch, name: view.text(ctx.data())})">
                  <mat-icon>autorenew</mat-icon>{{ 'workflows.refineGroup' | translate }}
                </button>
              }
              <div class="group-parameters"><ng-container *ngTemplateOutlet="fields; context: {$implicit: ctx.data()}" /></div>
              @if (ctx.data().iteration != null) { <small>{{ 'workflows.loopIteration' | translate: {iteration: ctx.data().iteration} }}</small> }
              @for (progress of ctx.data().progress || []; track progress.phase) {
                @if (progress.score != null) { <small>{{ 'workflows.score' | translate }} {{ progress.score * 100 | number:'1.0-2' }}%</small> }
              }
            </div>
          </svg:foreignObject>
          <handle type="target" position="left" id="left" /><handle type="source" position="right" id="right" />
          <handle type="target" position="top" id="top" /><handle type="source" position="bottom" id="bottom" />
        </svg:g>
      </ng-template>
      <ng-template let-ctx nodeHtml>
        @if (ctx.data().kind === 'condition' || ctx.data().kind === 'exit') {
          <div class="workflow-control" [class.workflow-condition]="ctx.data().kind === 'condition'"
            [class.in-group]="!!ctx.data().parent_id" [wcsMeasureNode]="ctx.node" (measured)="onMeasured($event)"
            [attr.data-control]="ctx.data().kind">
            <header><mat-icon>{{ ctx.data().icon }}</mat-icon><b>{{ view.text(ctx.data()) }}</b></header>
            @if (ctx.data().loop_until_key) { <p>{{ ctx.data().loop_until_key | translate }}</p> }
            @for (progress of ctx.data().progress || []; track progress.phase) {
              @if (progress.score != null) { <span>{{ 'workflows.score' | translate }} {{ progress.score * 100 | number:'1.0-2' }}%</span> }
            }
            <handle type="target" position="left" id="left" /><handle type="source" position="right" id="right" />
            <handle type="target" position="top" id="return" /><handle type="source" position="bottom" id="continue" />
          </div>
        } @else {
          <div class="parameter-node" [class.runtime-workflow]="mode === 'runtime'" [class.in-group]="!!ctx.data().parent_id"
            [wcsMeasureNode]="ctx.node" (measured)="onMeasured($event)" [attr.data-node-key]="ctx.node.id"
            [attr.data-workflow-id]="mode === 'runtime' ? ctx.node.id : null" [attr.data-kind]="ctx.data().kind"
            [attr.data-parent-group]="ctx.data().parent_id" [attr.data-state]="ctx.data().state_type">
            <header class="parameter-node-header" dragHandle>
              <mat-icon>{{ ctx.data().icon || 'account_tree' }}</mat-icon>
              <div><h3>{{ view.text(ctx.data()) }}</h3>
                @if (mode === 'runtime') { <span class="badge" [attr.data-tone]="tone(ctx.data().state_type)">{{ view.state(ctx.data().state_type) }}</span> }
                @else { <small>{{ ctx.data().parallel_branch ? ('workflows.parallelRegion' | translate) : nodeContext(ctx.data()) || ('workflows.flow' | translate) }}</small> }
              </div>
              <button mat-icon-button [attr.aria-label]="'workflows.focusNode' | translate: {name: view.text(ctx.data())}"
                (pointerdown)="$event.stopPropagation()" (click)="focus(ctx.node.id)"><mat-icon>center_focus_strong</mat-icon></button>
            </header>
            <ng-container *ngTemplateOutlet="fields; context: {$implicit: ctx.data()}" />
            @if (ctx.data().iteration != null) { <small>{{ 'workflows.loopIteration' | translate: {iteration: ctx.data().iteration} }}</small> }
            @for (progress of ctx.data().progress || []; track progress.phase) {
              <div class="workflow-progress"><span>{{ progress.completed }} / {{ progress.total }}</span>
                @if (progress.score != null) { <span>{{ 'workflows.score' | translate }} {{ progress.score * 100 | number:'1.0-2' }}%</span> }
                <mat-progress-bar [value]="progress.percent" />
              </div>
            }
            @if (ctx.data().task_graph?.nodes?.length) {
              <wcs-workflow-tasks [graph]="ctx.data().task_graph" [runtime]="mode === 'runtime'" (selected)="selected.emit($event)" />
            }
            <handle type="target" position="left" id="left" /><handle type="source" position="right" id="right" />
            <handle type="target" position="top" id="top" /><handle type="source" position="bottom" id="bottom" />
          </div>
        }
      </ng-template>
      <mini-map position="bottom-right" [scaleOnHover]="false" />
    </vflow>
    <ng-template #fields let-data>
      @if (mode !== 'runtime' && data.fields?.length) {
        <div class="parameter-node-fields" (pointerdown)="keepViewport(); $event.stopPropagation()" (mousedown)="$event.stopPropagation()"
          (keydown)="$event.key !== 'Escape' && $event.key !== 'Tab' && $event.stopPropagation()" (wheel)="$event.stopPropagation()">
          @if (mode === 'edit') {
            <wcs-parameters [nodeMode]="true" [fields]="data.fields" [value]="cardValues.get(data.task_run_id)"
              (valueChange)="updateValues(data, $event)" [directory]="directory" [models]="models" [services]="services" [options]="options" />
          } @else {
            <dl class="parameter-node-review">
              @for (field of reviewFields(data, false); track field.key) { <dt>{{ view.label(field) }}</dt><dd>{{ formatValue(field) }}</dd> }
            </dl>
            @if (reviewFields(data, true).length) {
              <details class="advanced-options"><summary>{{ 'common.advanced' | translate }}</summary>
                <dl class="parameter-node-review">
                  @for (field of reviewFields(data, true); track field.key) { <dt>{{ view.label(field) }}</dt><dd>{{ formatValue(field) }}</dd> }
                </dl>
              </details>
            }
          }
        </div>
      }
    </ng-template>`,
  styleUrl: './workflow-graph.scss',
})
export class WorkflowGraph implements OnChanges, AfterViewInit {
  private destroyRef = inject(DestroyRef);
  private element = inject<ElementRef<HTMLElement>>(ElementRef);
  private api = inject(Api);
  fullscreen = signal(false);
  @Input() graph: any = { nodes: [], edges: [] };
  @Input() mode: 'runtime' | 'edit' | 'review' = 'runtime';
  @Input() values: any = {};
  @Input() directory = '';
  @Input() models: any[] = [];
  @Input() services: any[] = [];
  @Input() options: Record<string, any[]> = {};
  @Input() retrying = new Set<string>();
  @Output() retryGroup = new EventEmitter<string>();
  @Output() refineGroup = new EventEmitter<{ id: string; name: string }>();
  @Output() valuesChange = new EventEmitter<any>();
  @Output() selected = new EventEmitter<any>();
  @Output() entered = new EventEmitter<any>();
  @ViewChild(VflowComponent) canvas?: VflowComponent;
  @ViewChild(VflowComponent, { read: ElementRef }) viewportElement?: ElementRef<HTMLElement>;
  view = inject(View);
  i18n = inject(I18n);
  tone = tone;
  nodes = signal<(HtmlTemplateNode | TemplateGroupNode)[]>([]);
  edges = signal<Edge[]>([]);
  cardValues = new Map<string, Record<string, any>>();
  focused = signal('');
  background = { type: 'dots' as const, gap: 24, size: 1, color: 'var(--mat-sys-outline-variant)', backgroundColor: 'var(--mat-sys-surface-container-low)' };
  optimization = { virtualization: true, lazyLoadTrigger: 'viewport' as const, virtualizationZoomThreshold: 0 };
  runtimeOptimization = { ...this.optimization, virtualizationZoomThreshold: 0.1 };
  private topology = '';
  private visible: any = { nodes: [], edges: [], groups: [] };
  private headers = new Map<string, number>();
  private frame = 0;
  private pendingFit = false;
  constructor() {
    effect(() => {
      this.i18n.locale();
      for (const edge of this.edges()) {
        const label = this.visible.edges.find((item: any) => edge.id === item.source + '>' + item.target)?.label_key;
        if (label) edge.edgeLabels!.update(labels => ({ ...labels, center: { ...labels.center!, text: this.i18n.t(label) } }));
      }
    });
    this.destroyRef.onDestroy(() => cancelAnimationFrame(this.frame));
  }
  planNodes(): any[] { return this.graph.nodes.filter((node: any) => node.kind === 'flow'); }
  flowCount() { return this.nodes().filter(node => node.data!().kind === 'flow' && !node.data!().parallel_region).length; }
  // A full parallel graph can fit below the zoom at which Vflow hides all cards.
  hasParallelRegion() { return this.graph.groups?.some((group: any) => group.parallel); }
  nodeContext(data: any) {
    if (!data.ancestors?.length || this.planNodes().filter(node => node.definitionKey === data.definitionKey).length < 2) return '';
    return data.ancestors.slice(-2).map((owner: any) => this.view.text(owner)).join(' / ');
  }
  headerHeight(id: string) { return this.headers.get(id) || 68; }
  groupBody(id: string, width: number, height: number) {
    const y = this.headerHeight(id) + 16;
    return { x: 16, y, width: width - 32, height: height - y - 16 };
  }
  groupSurface(width: number, height: number, body: ReturnType<WorkflowGraph['groupBody']>) {
    // Even-odd fill leaves a real opening: nested cutouts show the canvas grid,
    // while every workflow keeps its own solid header, rim and outer boundary.
    return roundedRectPath(0, 0, width, height, 20) +
      roundedRectPath(body.x, body.y, body.width, body.height, 12);
  }
  private fieldValue(field: any) {
    return field.valuePath.reduce((value: any, key: string) => value?.[key], this.values);
  }
  updateValues(node: any, value: any) {
    const result = structuredClone(this.values);
    for (const field of node.fields) {
      const path = field.valuePath;
      let owner = result;
      for (const key of path.slice(0, -1)) owner = owner[key] ||= {};
      owner[path.at(-1)] = value[field.key];
    }
    this.valuesChange.emit(result);
  }
  reviewFields(node: any, advanced: boolean) { return (node.fields || []).filter((field: any) => !!field.advanced === advanced); }
  formatValue(field: any) {
    const value = this.fieldValue(field);
    if (value == null) return this.i18n.t('parameters.auto');
    if (this.options[field.widget]) return this.options[field.widget].find(option => option.value === value)?.label || value;
    if (field.widget === 'model') return this.models.find(model => model.value === value)?.label || value;
    if (Array.isArray(value)) return value.length ? value.join(', ') : this.i18n.t('parameters.emptyList');
    if (typeof value === 'boolean') return this.i18n.t(value ? 'common.yes' : 'common.no');
    return String(value);
  }
  ngOnChanges(changes: SimpleChanges) {
    const previousScope = this.visible.scope;
    this.visible = this.mode === 'runtime' ? this.graph : projectWorkflowPlan(this.graph);
    if (this.mode === 'edit') {
      this.cardValues = new Map(
        this.visible.nodes.filter((node: any) => node.fields?.length).map((node: any) => [
          node.task_run_id,
          Object.fromEntries(node.fields.map((field: any) => [field.key, this.fieldValue(field)])),
        ]),
      );
    }
    const topology = JSON.stringify({
      scope: this.visible.scope,
      nodes: this.visible.nodes.map((node: any) => [node.task_run_id, node.parent_id, !!node.is_group]),
      edges: this.visible.edges, mode: this.mode === 'runtime' ? 'runtime' : 'plan',
    });
    const previous = new Map(this.nodes().map(node => [node.id, node]));
    const nodes = this.visible.nodes.map((data: any) => {
      const type = data.is_group ? 'template-group' : 'html-template';
      const existing = previous.get(data.task_run_id);
      const node: any = existing?.type === type ? existing : {
        id: data.task_run_id, type, point: signal({x: 0, y: 0}), data: signal(data),
        width: signal(data.kind === 'condition' ? 300 : data.kind === 'exit' ? 160 : 360),
        height: signal(200), parentId: signal(data.parent_id || null), draggable: signal(this.mode !== 'runtime'),
      };
      node.parentId.set(data.parent_id || null);
      if (JSON.stringify(node.data()) !== JSON.stringify(data)) node.data.set(data);
      return node;
    });
    if (topology === this.topology) {
      if (changes['mode']) { this.pendingFit = true; this.scheduleLayout(); }
      return;
    }
    this.topology = topology;
    this.nodes.set(nodes);
    const groupById = new Map<string, any>((this.visible.groups || []).map((group: any) => [group.id, group]));
    this.edges.set(this.visible.edges.map((edge: any) => ({
      id: edge.source + '>' + edge.target, source: edge.source, target: edge.target,
      sourceHandle: edge.sourceHandle || (!groupById.get(edge.group_id)?.loop && groupById.get(edge.group_id)?.depth % 2 ? 'bottom' : 'right'),
      targetHandle: edge.targetHandle || (!groupById.get(edge.group_id)?.loop && groupById.get(edge.group_id)?.depth % 2 ? 'top' : 'left'),
      curve: signal(edge.loop ? this.loopCurve : 'smooth-step' as const),
      markers: signal({ end: {type: 'arrow-closed' as const} }),
      edgeLabels: signal(edge.label_key ? {center: {type: 'default' as const, text: this.i18n.t(edge.label_key),
        style: {background: 'var(--mat-sys-surface)', color: 'var(--mat-sys-primary)', padding: '3px 8px', borderRadius: '8px'}}} : {}),
    })));
    if (this.visible.scope !== previousScope || changes['mode']) this.pendingFit = true;
    this.arrange();
    this.scheduleLayout();
  }
  onMeasured(id: string) { this.scheduleLayout(); }
  onHeaderMeasured(value: {id: string; height: number}) {
    if (this.headers.get(value.id) === value.height) return;
    this.headers.set(value.id, value.height);
    this.scheduleLayout();
  }
  private scheduleLayout() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (this.destroyRef.destroyed) return;
      this.arrange();
      if (this.pendingFit) requestAnimationFrame(() => { if (this.pendingFit) this.fit(true); });
    });
  }
  arrange() { layoutWorkflowGroups(this.visible, this.nodes(), this.headers); }
  private loopCurve = ({sourcePoint: a, targetPoint: b, edge}: any) => {
    const description = this.visible.edges.find((item: any) => edge.id === item.source + '>' + item.target);
    const group = this.visible.groups.find((item: any) => item.id === description.group_id);
    const members = this.nodes().filter(node => group.nodes.includes(node.id));
    const right = Math.max(...members.map(node => worldPoint(node, this.nodes()).x + node.width!())) + 55;
    const top = Math.min(...members.map(node => worldPoint(node, this.nodes()).y)) - 50;
    return { path: `M ${a.x} ${a.y} H ${right - 12} Q ${right} ${a.y} ${right} ${a.y - 12} V ${top + 12} Q ${right} ${top} ${right - 12} ${top} H ${b.x + 12} Q ${b.x} ${top} ${b.x} ${top + 12} V ${b.y}`,
      labelPoints: {center: {x: (right + b.x) / 2, y: top}} };
  };
  ngAfterViewInit() {
    const resize = new ResizeObserver(() => {
      if (this.mode !== 'runtime' && this.focused()) this.focusAfterLayout(this.focused());
      else if (this.pendingFit) this.scheduleLayout();
    });
    resize.observe(this.viewportElement!.nativeElement);
    this.destroyRef.onDestroy(() => resize.disconnect());
    requestAnimationFrame(() => this.fit(true));
  }
  async toggleFullscreen() {
    try {
      if (this.fullscreen()) await document.exitFullscreen();
      else await this.element.nativeElement.requestFullscreen();
    } catch (error) {
      this.api.error(error);
    }
  }
  onFullscreenChange() {
    const active = document.fullscreenElement === this.element.nativeElement;
    if (active === this.fullscreen()) return;
    this.fullscreen.set(active);
    this.pendingFit = true;
    requestAnimationFrame(() => requestAnimationFrame(() => this.fit(true)));
  }
  keepViewport() { this.pendingFit = false; }
  fit(automatic = false) {
    if (this.destroyRef.destroyed) return;
    this.canvas?.fitView({padding: 0.16});
    if (this.mode !== 'runtime' && this.canvas && this.canvas.viewport().zoom > 1) this.canvas.zoomTo(1);
    // The initial fit brings virtualized cards into view so they can measure.
    // Refit those measurements until the user pans, zooms or edits a parameter.
    if (!automatic) this.pendingFit = false;
  }
  focus(id: string) {
    this.pendingFit = false;
    this.focused.set(id);
    requestAnimationFrame(() => requestAnimationFrame(() => this.focusAfterLayout(id)));
  }
  private focusAfterLayout(id: string) {
    if (this.destroyRef.destroyed) return;
    const node = this.nodes().find(item => item.id === id);
    if (!node || !this.canvas || !this.viewportElement) return;
    if (node.type === 'template-group') { this.canvas.fitView({nodes: [id], padding: 0.16}); return; }
    const {width} = this.viewportElement.nativeElement.getBoundingClientRect();
    const point = worldPoint(node, this.nodes());
    const zoom = Math.min(1, (width - 32) / node.width!());
    this.canvas.viewportTo({x: width / 2 - (point.x + node.width!() / 2) * zoom, y: 24 - point.y * zoom, zoom});
  }
  zoom(factor: number) { this.keepViewport(); if (this.canvas) this.canvas.zoomTo(this.canvas.viewport().zoom * factor); }
}
