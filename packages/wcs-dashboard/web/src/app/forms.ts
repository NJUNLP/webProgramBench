import { View } from './view';
import { Component, Input, Output, EventEmitter, OnChanges, TemplateRef, ViewChild, inject, signal } from '@angular/core';
import { UI } from './shared';
import { Api } from './api';
import { MatIcon } from '@angular/material/icon';
import { MatDialog, MatDialogModule, MatDialogRef } from '@angular/material/dialog';
import { defaultParameters, parameterOptions } from './workflow-plan';
import { ViewportGrid, Pager } from './paging';

@Component({
  selector: 'wcs-model-selection',
  imports: [...UI, MatIcon, ViewportGrid, Pager],
  template: `
    <div class="model-selection-rows" wcsViewport [rowHeight]="76" [columnWidth]="10000"
      [gap]="8" (capacityChange)="size.set($event)">
      @for (item of rows(); track item.index) {
        <div class="model-selection-row">
          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'models.position' | translate: {index: item.index + 1} }}</mat-label>
            <mat-select [ngModel]="item.model" (ngModelChange)="set(item.index, $event)">
              @for (option of options; track option.value) {
                <mat-option [value]="option.value">{{ option.label }} · {{ option.provider }}</mat-option>
              }
              @if (!options.some(known(item.model))) { <mat-option [value]="item.model">{{ item.model }}</mat-option> }
            </mat-select>
          </mat-form-field>
          <button mat-icon-button [disabled]="item.index === 0" (click)="move(item.index, -1)"
            [attr.aria-label]="'models.moveUp' | translate"><mat-icon>arrow_upward</mat-icon></button>
          <button mat-icon-button [disabled]="item.index + 1 === value.length" (click)="move(item.index, 1)"
            [attr.aria-label]="'models.moveDown' | translate"><mat-icon>arrow_downward</mat-icon></button>
          <button mat-icon-button (click)="remove(item.index)" [attr.aria-label]="'common.remove' | translate">
            <mat-icon>delete</mat-icon>
          </button>
        </div>
      }
    </div>
    <div class="model-selection-footer">
      <button mat-stroked-button [disabled]="!options.length" (click)="add()">
        <mat-icon>add</mat-icon>{{ 'models.add' | translate }}
      </button>
      <wcs-pager [total]="value.length" [size]="size()" [page]="currentPage" (pageChange)="page = $event" />
    </div>`,
})
export class ModelSelection {
  @Input() value: string[] = [];
  @Input() options: any[] = [];
  @Output() valueChange = new EventEmitter<string[]>();
  size = signal(3);
  page = 0;
  known = (name: string) => (option: any) => option.value === name;
  get currentPage() { return Math.min(this.page, Math.max(0, Math.ceil(this.value.length / this.size()) - 1)); }
  rows() {
    return this.value.map((model, index) => ({model, index}))
      .slice(this.currentPage * this.size(), (this.currentPage + 1) * this.size());
  }
  set(index: number, model: string) { this.valueChange.emit(this.value.map((v, i) => i === index ? model : v)); }
  remove(index: number) { this.valueChange.emit(this.value.filter((_, i) => i !== index)); }
  add() {
    const model = this.options.find(option => !this.value.includes(option.value)) || this.options[0];
    this.valueChange.emit([...this.value, model.value]);
    this.page = Math.floor(this.value.length / this.size());
  }
  move(index: number, direction: number) {
    const result = [...this.value];
    [result[index], result[index + direction]] = [result[index + direction], result[index]];
    this.valueChange.emit(result);
    this.page = Math.floor((index + direction) / this.size());
  }
}

@Component({
  selector: 'wcs-parameters',
  imports: [...UI, MatIcon, MatDialogModule],
  template: `
    <div class="form-grid">
      @for (f of visible(false); track f.key) {
        <ng-container [ngTemplateOutlet]="field" [ngTemplateOutletContext]="{ f: f }" />
      }
    </div>
    @if (visible(true).length) {
      <details class="advanced-options">
        <summary>{{ 'common.advanced' | translate }}</summary>
        <div class="form-grid advanced-fields">
          @for (f of visible(true); track f.key) {
            <ng-container [ngTemplateOutlet]="field" [ngTemplateOutletContext]="{ f: f }" />
          }
        </div>
      </details>
    }
    <ng-template #field let-f="f">
      <div class="parameter-control" [class.node-control]="nodeMode">
        @if (nodeMode && value[f.key] === null && f.nullable) {
          <mat-form-field>
            <mat-label>{{ view.label(f) }}</mat-label>
            <mat-select
              [ngModel]="null"
              [canSelectNullableOptions]="true"
              (selectionChange)="$event.value === 'custom' && customValue(f)"
            >
              <mat-option [value]="null">{{ 'parameters.auto' | translate }}</mat-option>
              <mat-option value="custom">{{ 'parameters.custom' | translate }}</mat-option>
            </mat-select>
          </mat-form-field>
        } @else if (f.type === 'boolean') {
          <mat-checkbox [(ngModel)]="value[f.key]" (ngModelChange)="change()">{{
            view.label(f)
          }}</mat-checkbox>
        } @else if (f.enum) {
          <mat-form-field>
            <mat-label>{{ view.label(f) }}</mat-label>
            <mat-select
              [(ngModel)]="value[f.key]"
              (selectionChange)="change()"
              [required]="f.required"
            >
              @for (option of f.enum; track option) {
                <mat-option [value]="option">{{ option }}</mat-option>
              }
            </mat-select>
          </mat-form-field>
        } @else if (f.widget === 'model') {
          <mat-form-field class="span-2"
            ><mat-label>{{ view.label(f) }}</mat-label
            ><mat-select
              [(ngModel)]="value[f.key]"
              (selectionChange)="change()"
              [required]="f.required"
            >
              @for (m of models; track m.value) {
                <mat-option [value]="m.value">{{ m.label }} · {{ m.provider }}</mat-option>
              }
            </mat-select></mat-form-field
          >
          @if (!models.length) {
            <div class="inline-error span-2">{{ 'parameters.noModels' | translate }}</div>
          }
        } @else if (f.widget === 'service') {
          <mat-form-field
            ><mat-label>{{ view.label(f) }}</mat-label
            ><mat-select
              [(ngModel)]="value[f.key]"
              (selectionChange)="change()"
              [required]="f.required"
            >
              @for (s of services; track s.value) {
                <mat-option [value]="s.value">{{ s.label }}</mat-option>
              }
              @if (value[f.key] && !knownService(value[f.key])) {
                <mat-option [value]="value[f.key]">{{ value[f.key] }}</mat-option>
              }
            </mat-select></mat-form-field
          >
        } @else if (f.widget === 'infer' || f.widget === 'testsuite' || f.widget === 'experiment' || f.widget === 'recipe' || f.widget === 'generation_task' || f.widget === 'infer_image') {
          <mat-form-field class="span-2">
            <mat-label>{{ view.label(f) }}</mat-label>
            <mat-select [(ngModel)]="value[f.key]" (selectionChange)="change()" [required]="f.required">
              @for (option of choices(f); track option.value) {
                <mat-option [value]="option.value">{{ option.label }}@if (option.bound) { · {{ 'task_workflows.bound' | translate }} }</mat-option>
              }
            </mat-select>
          </mat-form-field>
          @if (!choices(f).length) {
            <div class="inline-error span-2">{{ (f.widget === 'recipe' ? 'task_workflows.no_recipes' : 'parameters.noArtifacts') | translate }}</div>
          }
        } @else if (f.widget === 'file') {
          <div class="file-field span-2">
            <label>{{ view.label(f) }}</label
            ><button mat-stroked-button (click)="pick(f)">
              <mat-icon>folder</mat-icon>
              {{ fileLabel(value[f.key]) || ('parameters.chooseFile' | translate) }}
            </button>
          </div>
        } @else if (f.type === 'array') {
          <mat-form-field
            ><mat-label>{{ view.label(f) }}</mat-label
            ><input
              matInput
              [ngModel]="(value[f.key] || []).join(', ')"
              (ngModelChange)="arrayValue(f, $event)"
              [placeholder]="'parameters.arrayHint' | translate"
          /></mat-form-field>
        } @else if (f.type === 'integer' || f.type === 'number') {
          <mat-form-field
            ><mat-label>{{ view.label(f) }}</mat-label
            ><input
              matInput
              type="number"
              [required]="f.required"
              [(ngModel)]="value[f.key]"
              (ngModelChange)="change()"
              [placeholder]="'parameters.defaultValue' | translate"
          /></mat-form-field>
        } @else {
          <mat-form-field
            ><mat-label>{{ view.label(f) }}</mat-label
            ><input
              matInput
              [(ngModel)]="value[f.key]"
              (ngModelChange)="change()"
              [required]="f.required"
          /></mat-form-field>
        }
        @if (nodeMode && f.nullable && value[f.key] !== null) {
          <button
            mat-icon-button
            [attr.aria-label]="'parameters.resetAuto' | translate: { name: view.label(f) }"
            (click)="value[f.key] = null; change()"
          >
            <mat-icon>restart_alt</mat-icon>
          </button>
        }
      </div>
    </ng-template>
    <ng-template #filePicker>
      <h2 mat-dialog-title>
        @if (picking(); as field) {
          {{ 'parameters.choose' | translate: { label: view.label(field) } }}
        }
      </h2>
      <mat-dialog-content class="parameter-file-picker">
        <div class="row">
          <button mat-button (click)="navigate('.')">
            {{ 'files.root' | translate }}
          </button>
          @if (folder !== '.') {
            <button mat-button (click)="up()">{{ 'files.parent' | translate }}</button>
          }
        </div>
        @for (e of files(); track e.path) {
          <button mat-button class="file-choice" [class.selected]="selectedFile()?.path === e.path"
            [attr.aria-pressed]="selectedFile()?.path === e.path"
            (click)="selectedFile.set(e)" (dblclick)="enter(e)">
            <mat-icon>{{ e.directory ? 'folder' : 'code' }}</mat-icon> {{ e.name }}
          </button>
        } @empty {
          <p class="calm-empty">{{ 'parameters.noFiles' | translate }}</p>
        }
      </mat-dialog-content>
      <mat-dialog-actions align="end">
        <button mat-button mat-dialog-close>{{ 'common.cancel' | translate }}</button>
        <button mat-flat-button [disabled]="!selectedFile()" (click)="choose()">{{ 'parameters.select' | translate }}</button>
      </mat-dialog-actions>
    </ng-template>
  `,
  styles: `
    .parameter-file-picker {
      display: flex;
      flex-direction: column;
      min-width: 0;
    }
    .parameter-file-picker .file-choice {
      justify-content: flex-start;
    }
    .parameter-file-picker .file-choice.selected {
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
    }
    .parameter-control {
      display: contents;
    }
    .node-control {
      display: flex;
      align-items: center;
      gap: 4px;
      min-width: 0;
    }
    .node-control > mat-form-field {
      flex: 1;
      min-width: 0;
    }
    :host.node-parameters {
      display: block;
    }
    :host.node-parameters .form-grid {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    :host.node-parameters .file-field {
      width: 100%;
      padding: 0;
      margin: 0;
      min-height: 52px;
      gap: 8px;
      border: 0;
    }
    :host.node-parameters .file-field label {
      min-width: 0;
      font-size: 12px;
    }
    :host.node-parameters .inline-error {
      margin: 0;
      padding: 8px;
    }
  `,
  host: { '[class.node-parameters]': 'nodeMode' },
})
export class Parameters implements OnChanges {
  view = inject(View);
  api = inject(Api);
  dialog = inject(MatDialog);
  @ViewChild('filePicker') filePicker!: TemplateRef<unknown>;
  dialogRef?: MatDialogRef<unknown>;
  @Input() fields: any[] = [];
  @Input() value: any = {};
  @Input() directory = '';
  @Input() models: any[] = [];
  @Input() services: any[] = [];
  @Input() options: Record<string, any[]> = {};
  @Input() nodeMode = false;
  @Output() valueChange = new EventEmitter<any>();
  picking = signal<any>(null);
  selectedFile = signal<any>(null);
  files = signal<any[]>([]);
  folder = '.';
  ngOnChanges() {
    const defaults = defaultParameters(this.fields, this.models, this.services, {}, this.options);
    for (const f of this.fields) {
      if (!(f.key in this.value)) {
        this.value[f.key] = defaults[f.key];
      }
    }
  }
  visible(advanced: boolean) {
    return this.fields.filter((f) => !!f.advanced === advanced);
  }
  choices(field: any) { return parameterOptions(field, this.options); }
  knownService(value: string) {
    return this.services.some((service) => service.value === value);
  }
  customValue(field: any) {
    this.value[field.key] =
      field.type === 'array' ? [] : ['integer', 'number'].includes(field.type) ? 0 : '';
    this.change();
  }
  fileLabel(v: string) {
    return v?.split('/').filter(Boolean).slice(-2).join('/');
  }
  change() {
    this.valueChange.emit({ ...this.value });
  }
  arrayValue(f: any, s: string) {
    this.value[f.key] = s.trim()
      ? s.split(',').map((v) => (f.item_type === 'integer' ? Number(v.trim()) : v.trim()))
      : null;
    this.change();
  }
  pick(f: any) {
    this.picking.set(f);
    this.selectedFile.set(null);
    this.files.set([]);
    this.folder = '.';
    const dialogRef = this.dialog.open(this.filePicker, {
      width: '640px', maxWidth: 'calc(100vw - 32px)', maxHeight: 'calc(100vh - 32px)',
    });
    this.dialogRef = dialogRef;
    dialogRef.afterClosed().subscribe(() => {
      if (this.dialogRef === dialogRef) {
        this.picking.set(null);
        this.dialogRef = undefined;
      }
    });
    this.loadFiles();
  }
  async loadFiles() {
    try {
      this.files.set(
        (
          await this.api.get(
            'files?directory=' +
              encodeURIComponent(this.directory) +
              '&path=' +
              encodeURIComponent(this.folder),
          )
        ).entries,
      );
    } catch (e) {
      this.api.error(e);
    }
  }
  up() {
    const parent = this.folder.substring(0, this.folder.lastIndexOf('/'));
    this.navigate(parent === this.directory ? '.' : parent || '.');
  }
  navigate(folder: string) {
    this.folder = folder;
    this.selectedFile.set(null);
    this.loadFiles();
  }
  enter(e: any) {
    if (e.directory) {
      this.navigate(e.path);
    }
  }
  choose() {
    const e = this.selectedFile();
    if (!e) return;
    const relative = e.path.startsWith(this.directory + '/')
      ? e.path.slice(this.directory.length + 1)
      : e.path;
    this.value[this.picking().key] = relative;
    this.change();
    this.dialogRef?.close();
  }
}
