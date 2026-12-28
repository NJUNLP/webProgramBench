import {
  Component,
  ChangeDetectionStrategy,
  ElementRef,
  OnDestroy,
  ViewChild,
  computed,
  inject,
  signal,
  afterRenderEffect,
  viewChild,
} from '@angular/core';
import { Api } from './api';
import { I18n } from './i18n';
import { View } from './view';
import { UI, ResultView } from './shared';
import { MatIcon } from '@angular/material/icon';

import {
  Kind,
  State,
  Span,
  Pool,
  allocationState,
  stateRuns,
  ownerRanges,
  rangeIndex,
} from './allocation-index';

interface MatrixCell {
  value: number;
  state: State;
  highlighted: boolean;
}
interface Cell extends MatrixCell {
  reservations: Span[];
  occupied: Span[];
}

@Component({
  selector: 'wcs-allocation-map',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [...UI, ResultView, MatIcon],
  templateUrl: './allocation-map.html',
  styleUrl: './allocation-map.scss',
})
export class AllocationMap implements OnDestroy {
  Math = Math;
  api = inject(Api);
  i18n = inject(I18n);
  view = inject(View);
  response = signal<any>(null);
  kind = signal<Kind>('ip');
  protocol = signal('tcp');
  poolKey = signal('');
  experiment = signal('');
  page = signal(0);
  activeSlot = signal(0);
  selected = signal<number | null>(null);
  dimensions = signal({ columns: 32, rows: 12, square: 14, width: 0, height: 0 });
  states: State[] = ['free', 'reserved', 'unmanaged', 'occupied'];
  private observer?: ResizeObserver;
  private wheelProgress = 0;
  private canvas = viewChild<ElementRef<HTMLCanvasElement>>('canvas');
  private ink = viewChild<ElementRef<HTMLElement>>('ink');
  private themeVersion = signal(0);
  private themeObserver: MutationObserver;
  private media = window.matchMedia('(prefers-color-scheme: dark)');
  private themeChanged = () => this.themeVersion.update((v) => v + 1);
  private paletteVersion = -1;
  private spriteKey = '';
  private sprites = new Map<string, HTMLCanvasElement>();
  private palette: Record<string, string> = {};
  private root: ElementRef<HTMLElement> = inject(ElementRef);

  data = computed(() => this.response()?.result?.data);
  pools = computed<Pool[]>(() =>
    (this.data()?.pools || []).filter((p: Pool) => p.kind === this.kind()),
  );
  pool = computed(() => this.pools().find((p) => p.key === this.poolKey()) || this.pools()[0]);
  capacity = computed(() => this.dimensions().columns * this.dimensions().rows);
  pages = computed(() =>
    this.pool() ? Math.ceil((this.pool().end - this.pool().start + 1) / this.capacity()) : 1,
  );
  currentPage = computed(() => Math.min(this.page(), this.pages() - 1));
  start = computed(() => (this.pool()?.start || 0) + this.currentPage() * this.capacity());
  end = computed(() => Math.min(this.pool()?.end || 0, this.start() + this.capacity() - 1));
  reservations = computed<Span[]>(() => this.relevant(this.data()?.reservations || []));
  occupied = computed<Span[]>(() => this.relevant(this.data()?.occupied || []));
  experiments = computed(() => this.data()?.experiments || []);
  selectedCell = computed(() =>
    this.selected() === null ? null : this.describe(this.selected()!),
  );
  segments = computed(() =>
    this.pool()
      ? stateRuns(this.pool(), this.reservations(), this.occupied(), this.data()?.sources || {})
      : [],
  );
  highlights = computed(() => ownerRanges(this.reservations(), this.occupied(), this.experiment()));
  stateLabels = computed(() => {
    const labels = {} as Record<State, string>;
    for (const state of [...this.states, 'unknown' as State])
      labels[state] = this.i18n.t('allocation.states.' + state);
    return labels;
  });
  counts = computed(() => {
    const result: Record<State, number> = {
      free: 0,
      reserved: 0,
      unmanaged: 0,
      occupied: 0,
      unknown: 0,
    };
    for (const range of this.segments()) result[range.state] += range.end - range.start + 1;
    return result;
  });
  cells = computed(() => {
    if (!this.pool()) return [];
    const states = this.segments(),
      highlights = this.highlights();
    const cells: MatrixCell[] = [];
    let stateIndex = Math.max(0, rangeIndex(states, this.start()));
    let highlightIndex = Math.max(0, rangeIndex(highlights, this.start()));
    for (let value = this.start(); value <= this.end(); value++) {
      while (stateIndex + 1 < states.length && value > states[stateIndex].end) stateIndex++;
      while (highlightIndex < highlights.length && value > highlights[highlightIndex].end)
        highlightIndex++;
      const state = states[stateIndex].state,
        highlight = highlights[highlightIndex];
      cells.push({
        value,
        state,
        highlighted: !!highlight && value >= highlight.start,
      });
    }
    return cells;
  });
  activeCell = computed(() => {
    const cell = this.cells()[Math.min(this.activeSlot(), this.cells().length - 1)];
    return cell
      ? { ...cell, ariaLabel: this.label(cell.value) + ' · ' + this.stateLabel(cell.state) }
      : undefined;
  });
  activePosition = computed(() => {
    const slot = Math.min(this.activeSlot(), this.cells().length - 1),
      d = this.dimensions();
    return {
      x: (slot % d.columns) * (d.square + 3),
      y: Math.floor(slot / d.columns) * (d.square + 3),
    };
  });

  @ViewChild('board') set board(element: ElementRef<HTMLElement> | undefined) {
    this.observer?.disconnect();
    if (!element) return;
    this.observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      const columns = Math.max(1, Math.floor((width + 3) / 18));
      const square = (width - 3 * (columns - 1)) / columns;
      const rows = Math.max(1, Math.floor((height + 3) / (square + 3)));
      const anchor = this.start();
      this.dimensions.set({ columns, rows, square, width, height });
      if (this.pool())
        this.page.set(Math.max(0, Math.floor((anchor - this.pool().start) / this.capacity())));
    });
    this.observer.observe(element.nativeElement);
  }
  constructor() {
    this.themeObserver = new MutationObserver(this.themeChanged);
    this.themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['style', 'class'],
    });
    this.media.addEventListener('change', this.themeChanged);
    afterRenderEffect({
      earlyRead: () => {
        const canvas = this.canvas()?.nativeElement,
          version = this.themeVersion();
        if (canvas && this.paletteVersion !== version) {
          for (const state of this.states) {
            const swatch = this.root.nativeElement.querySelector<HTMLElement>(
              '.swatch[data-state="' + state + '"]',
            );
            if (swatch) this.palette[state] = getComputedStyle(swatch).backgroundColor;
          }
          this.palette['ink'] = getComputedStyle(this.root.nativeElement).color;
          if (this.ink())
            this.palette['primary'] = getComputedStyle(this.ink()!.nativeElement).color;
          this.paletteVersion = version;
        }
        return {
          canvas,
          cells: this.cells(),
          dimensions: this.dimensions(),
          selected: this.selected(),
          filtered: !!this.experiment(),
          palette: this.palette,
        };
      },
      write: (frame) => {
        const { canvas, cells, dimensions, selected, filtered, palette } = frame();
        if (!canvas || !dimensions.width || !dimensions.height) return;
        const ratio = window.devicePixelRatio || 1;
        const width = Math.round(dimensions.width * ratio),
          height = Math.round(dimensions.height * ratio);
        if (canvas.width !== width) canvas.width = width;
        if (canvas.height !== height) canvas.height = height;
        const context = canvas.getContext('2d')!;
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
        context.clearRect(0, 0, dimensions.width, dimensions.height);
        const groups = new Map<string, number[]>();
        for (let i = 0; i < cells.length; i++) {
          const cell = cells[i],
            key = cell.state + (filtered ? (cell.highlighted ? '-highlighted' : '-dimmed') : '');
          const group = groups.get(key) || [];
          group.push(i);
          groups.set(key, group);
        }
        const pitch = dimensions.square + 3;
        const spriteKey = this.paletteVersion + ':' + dimensions.square + ':' + ratio;
        if (spriteKey !== this.spriteKey) {
          this.sprites.clear();
          this.spriteKey = spriteKey;
        }
        for (const [key, slots] of groups) {
          const state = key.split('-')[0],
            highlighted = key.endsWith('-highlighted');
          const imageKey = state + ':' + highlighted;
          let sprite = this.sprites.get(imageKey);
          if (!sprite) {
            sprite = document.createElement('canvas');
            sprite.width = sprite.height = Math.ceil(dimensions.square * ratio);
            const tile = sprite.getContext('2d')!;
            tile.setTransform(ratio, 0, 0, ratio, 0, 0);
            tile.beginPath();
            tile.roundRect(0.5, 0.5, dimensions.square - 1, dimensions.square - 1, 3);
            tile.fillStyle = palette[state] || palette['free'];
            tile.fill();
            tile.strokeStyle = highlighted ? palette['ink'] : '#7b859330';
            tile.lineWidth = 1;
            tile.stroke();
            if (state === 'unknown') {
              tile.clip();
              tile.strokeStyle = palette['ink'];
              tile.globalAlpha = 0.25;
              tile.beginPath();
              for (let x = -dimensions.square; x < dimensions.square; x += 6) {
                tile.moveTo(x, 0);
                tile.lineTo(x + dimensions.square, dimensions.square);
              }
              tile.stroke();
            }
            this.sprites.set(imageKey, sprite);
          }
          context.globalAlpha = key.endsWith('-dimmed') ? 0.35 : 1;
          for (const i of slots)
            context.drawImage(
              sprite,
              (i % dimensions.columns) * pitch,
              Math.floor(i / dimensions.columns) * pitch,
              dimensions.square,
              dimensions.square,
            );
        }
        context.globalAlpha = 1;
        const chosen = cells.findIndex((c) => c.value === selected);
        if (chosen >= 0) {
          context.strokeStyle = palette['primary'];
          context.lineWidth = 2;
          context.strokeRect(
            (chosen % dimensions.columns) * pitch - 1,
            Math.floor(chosen / dimensions.columns) * pitch - 1,
            dimensions.square + 2,
            dimensions.square + 2,
          );
        }
        canvas.dataset['start'] = String(cells[0]?.value ?? '');
        canvas.dataset['end'] = String(cells.at(-1)?.value ?? '');
        canvas.dataset['columns'] = String(dimensions.columns);
        canvas.dataset['square'] = String(dimensions.square);
        canvas.dataset['cells'] = String(cells.length);
      },
    });
    this.refresh();
  }
  async refresh() {
    try {
      this.response.set(await this.api.get('resources/allocations'));
    } catch (error) {
      this.api.error(error);
    }
  }
  relevant(spans: Span[]) {
    return spans.filter(
      (s) => s.kind === this.kind() && (s.kind === 'ip' || s.protocol === this.protocol()),
    );
  }
  describe(value: number): Cell {
    const reservations = this.reservations().filter((s) => s.start <= value && value <= s.end);
    const occupied = this.occupied().filter((s) => s.start <= value && value <= s.end);
    const state = allocationState(
      reservations.length > 0,
      occupied.length > 0,
      this.data()?.sources || {},
      this.kind(),
    );
    return {
      value,
      state,
      reservations,
      occupied,
      highlighted: [...reservations, ...occupied].some((s) => s.owners.includes(this.experiment())),
    };
  }
  label(value: number) {
    return this.kind() === 'port'
      ? String(value)
      : [24, 16, 8, 0].map((shift) => (value >>> shift) & 255).join('.');
  }
  stateLabel(state: State) {
    return this.stateLabels()[state];
  }
  switchKind(kind: Kind) {
    this.kind.set(kind);
    this.changePool();
  }
  changePool() {
    this.resetWheel();
    this.page.set(0);
    this.selected.set(null);
    this.highlight(this.experiment());
  }
  highlight(directory: string) {
    this.resetWheel();
    this.experiment.set(directory);
    if (!directory) return;
    for (const pool of this.pools()) {
      const first = [...this.reservations(), ...this.occupied()]
        .filter((s) => s.owners.includes(directory) && s.end >= pool.start && s.start <= pool.end)
        .sort((a, b) => a.start - b.start)[0];
      if (first) {
        this.poolKey.set(pool.key);
        this.page.set(
          Math.floor((Math.max(pool.start, first.start) - pool.start) / this.capacity()),
        );
        this.selected.set(Math.max(pool.start, first.start));
        return;
      }
    }
  }
  setPage(value: number) {
    this.resetWheel();
    this.page.set(
      Math.max(0, Math.min(this.pages() - 1, Number.isFinite(value) ? Math.trunc(value) : 0)),
    );
  }
  resetWheel() {
    this.wheelProgress = 0;
  }
  wheel(event: WheelEvent) {
    // Preserve browser zoom and horizontal gestures. Only the matrix owns vertical paging.
    if (event.ctrlKey || !event.deltaY || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
    event.preventDefault();
    // Accumulate small touchpad deltas; a notch is about 100px or three lines.
    const delta =
      event.deltaY *
      (event.deltaMode === WheelEvent.DOM_DELTA_LINE
        ? 100 / 3
        : event.deltaMode === WheelEvent.DOM_DELTA_PAGE
          ? 100
          : 1);
    if (Math.sign(delta) !== Math.sign(this.wheelProgress)) this.resetWheel();
    this.wheelProgress += delta;
    const pages = Math.trunc(this.wheelProgress / 100);
    if (pages) {
      const remainder = this.wheelProgress - pages * 100;
      this.setPage(this.currentPage() + pages);
      this.wheelProgress = remainder;
    }
  }
  locateState(state: State) {
    const span = this.segments().find((s) => s.state === state);
    if (span) {
      this.setPage(Math.floor((span.start - this.pool().start) / this.capacity()));
      this.selected.set(span.start);
    }
  }
  choose(cell: MatrixCell) {
    this.selected.set(cell.value);
    this.activeSlot.set(cell.value - this.start());
  }
  point(event: MouseEvent): number | null {
    const canvas = this.canvas()?.nativeElement;
    if (!canvas) return null;
    const box = canvas.getBoundingClientRect(),
      d = this.dimensions(),
      pitch = d.square + 3;
    const x = event.clientX - box.left,
      y = event.clientY - box.top;
    if (
      x < 0 ||
      y < 0 ||
      x >= d.width ||
      y >= d.height ||
      x % pitch > d.square ||
      y % pitch > d.square
    )
      return null;
    const slot = Math.floor(y / pitch) * d.columns + Math.floor(x / pitch);
    return slot < this.cells().length ? slot : null;
  }
  hover(event: PointerEvent) {
    const slot = this.point(event);
    if (slot !== null) this.activeSlot.set(slot);
  }
  pick(event: MouseEvent) {
    const slot = this.point(event);
    if (slot !== null) this.choose(this.cells()[slot]);
  }
  keyboard(event: KeyboardEvent) {
    const slot = Math.min(this.activeSlot(), this.cells().length - 1);
    const delta: Record<string, number> = {
      ArrowRight: 1,
      ArrowLeft: -1,
      ArrowDown: this.dimensions().columns,
      ArrowUp: -this.dimensions().columns,
    };
    if (!(event.key in delta)) return;
    const next = slot + delta[event.key];
    if (next < 0 || next >= this.cells().length) return;
    event.preventDefault();
    this.activeSlot.set(next);
  }
  ownerNames(spans: Span[]) {
    const owners = [...new Set(spans.flatMap((s) => s.owners))];
    return owners
      .map((owner) => this.view.experimentTitle(owner, this.experiments()))
      .join(this.i18n.t('common.listSeparator'));
  }
  evidence(spans: Span[]) {
    return [
      ...new Set(
        spans.map((s) => s.label + (s.host_ip && s.label !== s.host_ip ? ' · ' + s.host_ip : '')),
      ),
    ].join(this.i18n.t('common.listSeparator'));
  }
  ngOnDestroy() {
    this.observer?.disconnect();
    this.themeObserver.disconnect();
    this.media.removeEventListener('change', this.themeChanged);
  }
}
