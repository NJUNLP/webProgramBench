/** Transient indexes of numeric ranges; pool size never determines index size. */
export type Kind = 'ip' | 'port';
export type State = 'free' | 'reserved' | 'unmanaged' | 'occupied' | 'unknown';
export interface Range {
  start: number;
  end: number;
}
export interface Span extends Range {
  kind: Kind;
  protocol?: string;
  owners: string[];
  label: string;
  host_ip?: string;
  source: string;
}
export interface Pool extends Range {
  key: string;
  kind: Kind;
}
export interface StateRun extends Range {
  state: State;
}
export interface Sources {
  ledger?: boolean;
  docker?: boolean;
  host?: boolean;
}

export function allocationState(
  allocated: boolean,
  occupied: boolean,
  sources: Sources,
  kind: Kind,
): State {
  const allocationKnown = allocated || sources.ledger;
  const occupationKnown = occupied || (sources.docker && (kind === 'ip' || sources.host));
  return !allocationKnown || !occupationKnown
    ? 'unknown'
    : allocated
      ? occupied
        ? 'occupied'
        : 'reserved'
      : occupied
        ? 'unmanaged'
        : 'free';
}

/** Sweep boundaries once, retaining counts so nested/duplicate reservations stay exact. */
export function stateRuns(
  pool: Pool,
  reservations: Span[],
  occupied: Span[],
  sources: Sources,
): StateRun[] {
  const changes = new Map<number, [number, number]>([
    [pool.start, [0, 0]],
    [pool.end + 1, [0, 0]],
  ]);
  const change = (point: number, kind: 0 | 1, amount: number) => {
    const delta = changes.get(point) || [0, 0];
    delta[kind] += amount;
    changes.set(point, delta);
  };
  for (const [spans, kind] of [
    [reservations, 0],
    [occupied, 1],
  ] as const) {
    for (const span of spans) {
      const start = Math.max(pool.start, span.start),
        end = Math.min(pool.end, span.end);
      if (start <= end) {
        change(start, kind, 1);
        change(end + 1, kind, -1);
      }
    }
  }
  const points = [...changes.keys()].sort((a, b) => a - b);
  const result: StateRun[] = [];
  let allocated = 0,
    used = 0;
  for (let i = 0; i < points.length - 1; i++) {
    const start = points[i],
      delta = changes.get(start)!;
    allocated += delta[0];
    used += delta[1];
    const state = allocationState(allocated > 0, used > 0, sources, pool.kind);
    const previous = result.at(-1),
      end = points[i + 1] - 1;
    if (previous?.state === state) previous.end = end;
    else result.push({ start, end, state });
  }
  return result;
}

/** Highlight ownership is independent of global state/counts and of the selected page. */
export function ownerRanges(reservations: Span[], occupied: Span[], owner: string): Range[] {
  if (!owner) return [];
  const spans = [...reservations, ...occupied]
    .filter((s) => s.owners.includes(owner))
    .sort((a, b) => a.start - b.start);
  const result: Range[] = [];
  for (const span of spans) {
    const previous = result.at(-1);
    if (previous && span.start <= previous.end + 1) previous.end = Math.max(previous.end, span.end);
    else result.push({ start: span.start, end: span.end });
  }
  return result;
}

/** Find the range starting at/before an address; callers check its end for gaps. */
export function rangeIndex(ranges: Range[], value: number): number {
  let low = 0,
    high = ranges.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (ranges[middle].start <= value) low = middle + 1;
    else high = middle;
  }
  return low - 1;
}
