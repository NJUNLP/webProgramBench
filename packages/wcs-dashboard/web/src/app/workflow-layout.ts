import * as dagre from '@dagrejs/dagre';

/** Lay out child graphs first, then let Dagre place the resulting group boxes. */
export function layoutWorkflowGroups(graph: any, nodes: any[], headers: Map<string, number>) {
  const byId = new Map<string, any>(nodes.map(node => [node.id, node]));
  const groups = new Map<string, any>((graph.groups || []).map((group: any) => [group.id, group]));
  function layout(id: string) {
    const group = groups.get(id);
    if (!group) return;
    for (const child of group.nodes) if (groups.has(child)) layout(child);
    const padding = group.drawn ? 28 : 0;
    const header = group.drawn ? headers.get(id) || 68 : 0;
    const points = new Map<string, { x: number; y: number }>();
    let width = 0, height = 0;
    if (group.parallel) {
      for (const child of group.nodes) {
        const node = byId.get(child);
        points.set(child, { x: width, y: 0 });
        width += node.width() + 44;
        height = Math.max(height, node.height());
      }
      width = Math.max(0, width - 44);
    } else if (group.loop) {
      const loop = group.loop;
      let initialY = 70, initialWidth = 0;
      for (const child of loop.initial) {
        const node = byId.get(child);
        points.set(child, { x: 0, y: initialY });
        initialY += node.height() + 40;
        initialWidth = Math.max(initialWidth, node.width());
      }
      const condition = byId.get(loop.condition), body = byId.get(loop.body), exit = byId.get(loop.exit);
      const x = initialWidth + 100;
      points.set(loop.condition, { x, y: 70 });
      points.set(loop.exit, { x: x + condition.width() + 100, y: 70 + (condition.height() - exit.height()) / 2 });
      points.set(loop.body, { x, y: Math.max(initialY, 70 + condition.height()) + 100 });
      width = Math.max(x + body.width(), x + condition.width() + 100 + exit.width()) + 96;
      height = points.get(loop.body)!.y + body.height();
    } else {
      const chart = new dagre.graphlib.Graph().setGraph({
        rankdir: group.depth % 2 ? 'TB' : 'LR', nodesep: 44, ranksep: 80, marginx: 0, marginy: 0,
      }).setDefaultEdgeLabel(() => ({}));
      for (const child of group.nodes) {
        const node = byId.get(child);
        chart.setNode(child, { width: node.width(), height: node.height() });
      }
      for (const edge of group.edges) if (!edge.loop) chart.setEdge(edge.source, edge.target);
      dagre.layout(chart);
      for (const child of group.nodes) {
        const node = byId.get(child), point = chart.node(child);
        points.set(child, { x: point.x - node.width() / 2, y: point.y - node.height() / 2 });
        width = Math.max(width, point.x + node.width() / 2);
        height = Math.max(height, point.y + node.height() / 2);
      }
    }
    const owner = byId.get(id);
    if (owner) {
      owner.width.set(Math.max(400, width + 2 * padding));
      owner.height.set(header + height + 2 * padding);
    }
    for (const [child, point] of points) byId.get(child).point.set({ x: point.x + padding, y: point.y + header + padding });
  }
  const root = groups.has(graph.root) ? graph.root : groups.has(graph.scope) ? graph.scope : null;
  if (root) layout(root);
  else if (nodes.length === 1) nodes[0].point.set({ x: 0, y: 0 });
}

export function worldPoint(node: any, nodes: any[]): { x: number; y: number } {
  const point = node.point();
  const parent = nodes.find(item => item.id === node.parentId?.());
  if (!parent) return point;
  const origin = worldPoint(parent, nodes);
  return { x: origin.x + point.x, y: origin.y + point.y };
}
