import {
  AfterViewInit,
  ChangeDetectorRef,
  ChangeDetectionStrategy,
  Component,
  Directive,
  ElementRef,
  EventEmitter,
  Input,
  OnChanges,
  OnDestroy,
  Output,
  inject,
} from '@angular/core';
import { MatIcon } from '@angular/material/icon';
import * as dagre from '@dagrejs/dagre';
import { UI } from './shared';
import { View, tone } from './view';

@Directive({ selector: '[wcsMeasureTask]' })
class MeasureTask implements AfterViewInit, OnDestroy {
  @Input({ required: true }) wcsMeasureTask!: string;
  @Output() measured = new EventEmitter<{ id: string; height: number }>();
  private element = inject<ElementRef<HTMLElement>>(ElementRef);
  private height = 0;
  private observer = new ResizeObserver(() => {
    const height = this.element.nativeElement.offsetHeight;
    if (height && height !== this.height) {
      this.height = height;
      this.measured.emit({ id: this.wcsMeasureTask, height });
    }
  });
  ngAfterViewInit() {
    this.observer.observe(this.element.nativeElement);
  }
  ngOnDestroy() {
    this.observer.disconnect();
  }
}

/** A compact read-only task diagram inside a workflow card. */
@Component({
  selector: 'wcs-workflow-tasks',
  imports: [...UI, MatIcon, MeasureTask],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `@if (nodes.length) {
    <svg
      class="task-miniature"
      [attr.viewBox]="'0 0 ' + width + ' ' + height"
      [style.height.px]="height"
      [attr.aria-label]="'workflows.containedTasks' | translate"
    >
      @for (edge of paths; track edge.id) {
        <path [attr.d]="edge.d" />
      }
      @for (node of nodes; track node.task_run_id) {
        @if (node.loop_until_key) {
          <path
            class="loop-back"
            [attr.d]="
              'M' +
              (node.x + 24) +
              ',' +
              (node.y + node.height - 16) +
              ' h-16 v-' +
              (node.height - 32) +
              ' h16'
            "
          />
        }
        <foreignObject
          [attr.x]="node.x + (node.loop_until_key ? 24 : 0)"
          [attr.y]="node.y"
          width="144"
          [attr.height]="node.height"
        >
          <button
            class="mini-task"
            [wcsMeasureTask]="node.task_run_id"
            (measured)="onMeasured($event)"
            [class.interactive]="runtime && node.state_type !== 'NOT_STARTED'"
            [attr.data-task-id]="node.task_run_id"
            [attr.data-native-task-id]="node.native_task_run_id || node.task_run_id"
            [attr.data-state]="node.state_type"
            [attr.data-tone]="tone(node.state_type)"
            [disabled]="!runtime || node.state_type === 'NOT_STARTED'"
            [title]="view.text(node)"
            (click)="select(node)"
          >
            <span class="mini-title"
              ><mat-icon>{{ node.icon || 'terminal' }}</mat-icon
              ><b>{{ view.text(node) }}</b></span
            >
            @if (node.loop_until_key) {
              <small class="loop-condition" [title]="node.loop_until_key | translate"
                ><mat-icon>sync</mat-icon>{{ node.loop_until_key | translate }}</small
              >
            }
            @if (node.state_type) {
              <small class="badge" [attr.data-tone]="tone(node.state_type)">{{ view.state(node.state_type) }}</small>
            }
            @if (current(node); as progress) {
              @if (progress.iteration != null) {
                <small>{{
                  'workflows.loopIteration' | translate: { iteration: progress.iteration }
                }}</small>
              }
              <small class="mini-progress"
                >{{ progress.completed ?? ''
                }}{{
                  progress.total != null ? ' / ' + progress.total : progress.percent + '%'
                }}</small
              >
              <mat-progress-bar mode="determinate" [value]="progress.percent" />
            }
          </button>
        </foreignObject>
      }
    </svg>
  }`,
  styles: `
    :host {
      display: block;
      min-width: 0;
    }
    svg {
      display: block;
      width: 100%;
      max-height: 250px;
      overflow: visible;
    }
    path {
      fill: none;
      stroke: var(--mat-sys-outline);
      stroke-width: 1.5;
    }
    .loop-back {
      stroke: var(--mat-sys-primary);
      stroke-dasharray: 3 3;
    }
    .loop-condition {
      display: flex;
      align-items: center;
      gap: 4px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .loop-condition mat-icon {
      font-size: 14px;
      width: 14px;
      height: 14px;
    }
    .mini-task {
      width: 140px;
      min-height: 76px;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 10px;
      background: var(--mat-sys-surface-container);
      color: var(--mat-sys-on-surface);
      padding: 8px;
      display: flex;
      flex-direction: column;
      gap: 4px;
      text-align: left;
      font: inherit;
      font-size: 12px;
      box-sizing: border-box;
    }
    .mini-task:disabled {
      opacity: 1;
    }
    .interactive {
      cursor: pointer;
    }
    .mini-task[data-tone='bad'] {
      border-color: var(--mat-sys-error);
    }
    .mini-task[data-state='RUNNING'] {
      border-color: var(--mat-sys-primary);
      box-shadow: inset 0 0 0 1px var(--mat-sys-primary);
    }
    .mini-task:is([data-state='NOT_STARTED'], [data-state='PENDING'], [data-state='SCHEDULED']) {
      opacity: .5;
      background: var(--mat-sys-surface-container-low);
    }
    .mini-task .badge { align-self: flex-start; padding: 1px 6px; font-size: 11px; }
    .mini-title {
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
    }
    b {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font-weight: 500;
    }
    mat-icon {
      font-size: 18px;
      width: 18px;
      height: 18px;
      flex: none;
    }
    small {
      font-size: 11px;
      line-height: 16px;
      flex-shrink: 0;
    }
    mat-progress-bar {
      margin-top: auto;
      flex-shrink: 0;
    }
  `,
})
export class WorkflowTasks implements OnChanges, OnDestroy {
  @Input() graph: any = { nodes: [], edges: [] };
  @Input() runtime = false;
  @Output() selected = new EventEmitter<any>();
  view = inject(View);
  tone = tone;
  nodes: any[] = [];
  paths: any[] = [];
  width = 320;
  height = 0;
  private topology = '';
  private taskHeights = new Map<string, number>();
  private measureFrame: number | null = null;
  private changeDetector = inject(ChangeDetectorRef);
  select(node: any) {
    this.selected.emit({ ...node, task_run_id: node.native_task_run_id || node.task_run_id });
  }
  current(node: any) {
    const values =
      node.progress?.toSorted((a: any, b: any) =>
        (b.updated || '').localeCompare(a.updated || ''),
      ) || [];
    return values.length
      ? { ...values.find((value: any) => value.iteration != null), ...values[0] }
      : null;
  }
  ngOnChanges() {
    const topology = JSON.stringify({
      nodes: (this.graph.nodes || []).map((node: any) => [node.task_run_id, node.loop_until_key]),
      edges: this.graph.edges || [],
    });
    if (topology === this.topology) {
      const previous = new Map(this.nodes.map((node) => [node.task_run_id, node]));
      this.nodes = (this.graph.nodes || []).map((node: any) => ({
        ...node,
        x: previous.get(node.task_run_id).x,
        y: previous.get(node.task_run_id).y,
        height: previous.get(node.task_run_id).height,
      }));
      return;
    }
    this.topology = topology;
    const ids = new Set((this.graph.nodes || []).map((node: any) => node.task_run_id));
    for (const id of this.taskHeights.keys())
      if (!ids.has(id)) this.taskHeights.delete(id);
    this.layout();
  }
  onMeasured({ id, height }: { id: string; height: number }) {
    if (this.taskHeights.get(id) === height) return;
    this.taskHeights.set(id, height);
    if (this.measureFrame !== null) return;
    this.measureFrame = requestAnimationFrame(() => {
      this.measureFrame = null;
      this.layout();
      this.changeDetector.markForCheck();
    });
  }
  ngOnDestroy() {
    if (this.measureFrame !== null) cancelAnimationFrame(this.measureFrame);
  }
  private nodeHeight(node: any) {
    return (this.taskHeights.get(node.task_run_id) ?? (node.loop_until_key ? 124 : 76)) + 4;
  }
  private layout() {
    const layout = new dagre.graphlib.Graph()
      .setGraph({ rankdir: 'TB', nodesep: 20, ranksep: 24, marginx: 4, marginy: 4 })
      .setDefaultEdgeLabel(() => ({}));
    for (const node of this.graph.nodes || [])
      layout.setNode(node.task_run_id, {
        width: node.loop_until_key ? 168 : 144,
        height: this.nodeHeight(node),
      });
    for (const edge of this.graph.edges || []) layout.setEdge(edge.source, edge.target);
    dagre.layout(layout);
    this.nodes = (this.graph.nodes || []).map((node: any) => {
      const point = layout.node(node.task_run_id);
      return {
        ...node,
        x: point.x - (node.loop_until_key ? 84 : 72),
        y: point.y - this.nodeHeight(node) / 2,
        height: this.nodeHeight(node),
      };
    });
    this.width = Math.max(152, layout.graph().width || 0);
    this.height = Math.max(0, layout.graph().height || 0);
    this.paths = (this.graph.edges || []).map((edge: any) => ({
      id: edge.source + '>' + edge.target,
      d: layout
        .edge(edge.source, edge.target)
        .points.map((p: any, i: number) => (i ? 'L' : 'M') + p.x + ',' + p.y)
        .join(' '),
    }));
  }
}
