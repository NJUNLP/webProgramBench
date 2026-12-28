import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  OnChanges,
  Output,
  inject,
  signal,
} from '@angular/core';
import { ScrollingModule } from '@angular/cdk/scrolling';
import { UI } from './shared';
import { MatIcon } from '@angular/material/icon';
import { View, tone } from './view';

@Component({
  selector: 'wcs-workflow-tree',
  imports: [...UI, ScrollingModule, MatIcon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: ` <cdk-virtual-scroll-viewport
    itemSize="48"
    role="tree"
    [attr.aria-label]="'workflows.tree' | translate"
  >
    <div
      *cdkVirtualFor="let row of rows(); trackBy: track"
      class="workflow-tree-row"
      role="treeitem"
      [attr.aria-level]="row.depth + 1"
      [attr.aria-selected]="selectedKey === row.node.key"
      [attr.aria-expanded]="row.node.children?.length ? expanded.has(row.key) : null"
      [class.selected]="selectedKey === row.node.key"
      [style.padding-left.px]="row.depth * 18"
    >
      @if (row.node.children?.length) {
        <button
          mat-icon-button
          class="tree-toggle"
          (click)="toggle(row)"
          [attr.aria-label]="
            (expanded.has(row.key) ? 'workflows.collapse' : 'workflows.expand')
              | translate: { name: view.text(row.node) }
          "
        >
          <mat-icon>{{ expanded.has(row.key) ? 'remove' : 'add' }}</mat-icon>
        </button>
      } @else {
        <span class="tree-toggle"></span>
      }
      <button class="tree-label" (click)="chosen.emit(row.node)" [title]="view.text(row.node)">
        <mat-icon>{{
          row.node.icon || (row.node.kind === 'flow' ? 'account_tree' : 'terminal')
        }}</mat-icon>
        <h3>{{ view.text(row.node) }}</h3>
        @if (row.node.state_type) {
          <span
            class="tree-state"
            [attr.data-tone]="tone(row.node.state_type)"
            [title]="view.state(row.node.state_type)"
          ></span>
        }
      </button>
    </div>
  </cdk-virtual-scroll-viewport>`,
  styles: `
    :host {
      display: flex;
      min-height: 0;
      min-width: 0;
      height: 100%;
    }
    cdk-virtual-scroll-viewport {
      flex: 1;
      min-width: 0;
    }
    .workflow-tree-row {
      display: flex;
      align-items: center;
      height: 48px;
      box-sizing: border-box;
      border-radius: 10px;
    }
    .workflow-tree-row.selected {
      background: var(--mat-sys-secondary-container);
    }
    .tree-toggle {
      flex: none;
      width: 40px;
      height: 40px;
      --mat-icon-button-state-layer-size: 40px;
    }
    .tree-label {
      flex: 1;
      min-width: 0;
      display: flex;
      align-items: center;
      gap: 10px;
      border: 0;
      background: none;
      color: inherit;
      cursor: pointer;
      height: 44px;
      padding: 0 8px 0 0;
      text-align: left;
    }
    h3 {
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font: inherit;
      margin: 0;
    }
    .tree-state {
      flex: none;
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--mat-sys-outline);
    }
    .tree-state[data-tone='good'] {
      background: #329267;
    }
    .tree-state[data-tone='completed'] {
      background: var(--mat-sys-primary);
    }
    .tree-state[data-tone='bad'] {
      background: var(--mat-sys-error);
    }
  `,
})
export class WorkflowTree implements OnChanges {
  @Input() nodes: any[] = [];
  @Input() selectedKey = '';
  @Output() chosen = new EventEmitter<any>();
  view = inject(View);
  tone = tone;
  expanded = new Set<string>();
  rows = signal<{ node: any; depth: number; key: string }[]>([]);
  private knownRoots = new Set<string>();
  track = (_: number, row: any) => row.key;
  ngOnChanges() {
    for (const node of this.nodes) {
      if (!this.knownRoots.has(node.key)) this.expanded.add(node.key);
      this.knownRoots.add(node.key);
    }
    this.rebuild();
  }
  toggle(node: any) {
    if (this.expanded.has(node.key)) this.expanded.delete(node.key);
    else this.expanded.add(node.key);
    this.rebuild();
  }
  private rebuild() {
    const rows: { node: any; depth: number; key: string }[] = [];
    const visit = (nodes: any[], depth: number, parent = '') => {
      for (const node of nodes) {
        const key = parent ? parent + '::' + node.key : node.key;
        rows.push({ node, depth, key });
        if (this.expanded.has(key)) visit(node.children || [], depth + 1, key);
      }
    };
    visit(this.nodes, 0);
    this.rows.set(rows);
  }
}
