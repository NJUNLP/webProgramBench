import { CommonModule } from '@angular/common';
import {
  AfterViewInit,
  Component,
  Directive,
  ElementRef,
  EventEmitter,
  Input,
  OnDestroy,
  Output,
  inject,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { TranslatePipe } from '@ngx-translate/core';
import { MatIcon } from '@angular/material/icon';

/** Presentation capacity follows available space; it never limits the underlying data. */
@Directive({ selector: '[wcsViewport]', exportAs: 'wcsViewport' })
export class ViewportGrid implements AfterViewInit, OnDestroy {
  private element: ElementRef<HTMLElement> = inject(ElementRef);
  @Input() rowHeight = 164;
  @Input() columnWidth = 270;
  @Input() gap = 14;
  @Output() capacityChange = new EventEmitter<number>();
  columns = signal(1);
  private capacity = 0;
  private observer = new ResizeObserver(([entry]) => {
    const { width, height } = entry.contentRect;
    const columns = Math.max(1, Math.floor((width + this.gap) / (this.columnWidth + this.gap)));
    const rows = Math.max(1, Math.floor((height + this.gap) / (this.rowHeight + this.gap)));
    this.columns.set(columns);
    if (rows * columns !== this.capacity) {
      this.capacity = rows * columns;
      this.capacityChange.emit(this.capacity);
    }
  });
  ngAfterViewInit() {
    this.observer.observe(this.element.nativeElement);
  }
  ngOnDestroy() {
    this.observer.disconnect();
  }
}

@Component({
  selector: 'wcs-pager',
  imports: [CommonModule, FormsModule, MatButtonModule, TranslatePipe, MatIcon],
  template: `<div class="paging" [attr.aria-label]="'common.pagination' | translate">
    <span class="paging-caption">{{
      'common.showing'
        | translate
          : {
              start: total ? index * size + 1 : 0,
              end: Math.min(total, (index + 1) * size),
              total: total,
            }
    }}</span>
    <span class="paging-controls"
      ><button
        mat-icon-button
        [disabled]="index === 0"
        [attr.aria-label]="'common.previousPage' | translate"
        (click)="go(index - 1)"
      >
        <mat-icon>arrow_back</mat-icon>
      </button>
      <label
        ><span>{{ 'common.page' | translate }}</span
        ><input
          type="number"
          [attr.aria-label]="'common.page' | translate"
          [ngModel]="index + 1"
          (ngModelChange)="go($event - 1)"
          min="1"
          [max]="pages"
        /><span>/ {{ pages | number }}</span></label
      >
      <button
        mat-icon-button
        [disabled]="index + 1 >= pages"
        [attr.aria-label]="'common.nextPage' | translate"
        (click)="go(index + 1)"
      >
        <mat-icon iconPositionEnd>arrow_forward</mat-icon></button
    ></span>
  </div>`,
  styles: `
    :host {
      display: block;
      flex: none;
      min-width: 0;
      container-type: inline-size;
    }
    .paging {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      min-height: 40px;
      padding: 6px 4px;
      font-size: 12px;
      color: var(--mat-sys-on-surface-variant);
    }
    .paging-controls,
    .paging label {
      display: flex;
      align-items: center;
      gap: 5px;
      white-space: nowrap;
    }
    .paging input {
      width: 54px;
      padding: 3px 5px;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 6px;
      background: var(--mat-sys-surface);
      color: var(--mat-sys-on-surface);
    }
    .paging-controls {
      margin-left: auto;
    }
    @container (max-width:380px) {
      .paging-caption {
        display: none;
      }
      .paging-controls {
        margin: auto;
      }
      .paging {
        gap: 0;
      }
    }
  `,
})
export class Pager {
  @Input() total = 0;
  @Input() size = 1;
  @Input() page = 0;
  @Output() pageChange = new EventEmitter<number>();
  Math = Math;
  get pages() {
    return Math.max(1, Math.ceil(this.total / this.size));
  }
  get index() {
    return Math.max(0, Math.min(this.page, this.pages - 1));
  }
  go(value: number) {
    this.pageChange.emit(
      Math.max(0, Math.min(this.pages - 1, Number.isFinite(value) ? Math.trunc(value) : 0)),
    );
  }
}
