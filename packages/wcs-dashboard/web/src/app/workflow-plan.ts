import { workflowDefinitions } from './view';

function byScope<T>(items: T[], scope: (item: T) => string) {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = scope(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  return groups;
}

function edgesBetween(children: any[]) {
  const siblings = new Set(children.map((child) => child.key));
  return children.flatMap((child) =>
    (child.after || [])
      .filter((source: string) => siblings.has(source))
      .map((source: string) => ({ source, target: child.key })),
  );
}

/** Preserve native workflow boundaries and each occurrence's parameter path. */
export function workflowPlan(definition: any) {
  if (!definition) return { nodes: [], edges: [], root: '', scope: '' };
  function occurrence(node: any, parent = '', ancestors: any[] = []): any {
    const key = parent ? parent + '::' + node.key : node.key;
    const children = (node.children || []).map((child: any) =>
      occurrence(child, key, [...ancestors, { key, title: node.title, title_key: node.title_key }]),
    );
    const siblings = new Map(children.map((child: any) => [child.definitionKey, child.key]));
    for (const child of children)
      child.after = (child.after || []).map((source: string) => siblings.get(source) || source);
    return { ...node, key, definitionKey: node.key, scope_id: parent, ancestors, children };
  }
  definition = occurrence(definition);
  const flows = workflowDefinitions([definition]).filter((item: any) => item.kind === 'flow');
  const nodes = new Map<string, any>(
    flows.map((item: any) => [
      item.key,
      {
        ...item,
        task_run_id: item.key,
        fields: [],
        flow_children: (item.children || [])
          .filter((child: any) => child.kind === 'flow')
          .map((child: any) => child.key),
        task_graph: {
          nodes: (item.children || [])
            .filter((child: any) => child.kind === 'task')
            .map((task: any) => ({ ...task, task_run_id: task.key })),
          edges: edgesBetween((item.children || []).filter((child: any) => child.kind === 'task')),
        },
      },
    ]),
  );
  const taskOwners = new Map<string, string[]>();
  for (const flow of flows)
    for (const child of flow.children || [])
      if (child.kind === 'task')
        taskOwners.set(child.definitionKey, [
          ...(taskOwners.get(child.definitionKey) || []),
          flow.key,
        ]);
  function bind(fields: any[], path: string[], fallbacks: string[]) {
    for (const field of fields) {
      const owners = field.node
        ? flows
            .filter(
              (flow: any) =>
                fallbacks.some(
                  (owner) => flow.key === owner || flow.key.startsWith(owner + '::'),
                ) &&
                (flow.definitionKey === field.node ||
                  (taskOwners.get(field.node) || []).includes(flow.key)),
            )
            .map((flow: any) => flow.key)
        : fallbacks;
      const targets = owners.length ? owners : fallbacks;
      if (field.type === 'object' && field.fields) {
        bind(field.fields, [...path, field.key], targets);
      } else {
        const valuePath = [...path, field.key];
        for (const key of targets) {
          nodes.get(key)!.fields.push({ ...field, key: valuePath.join('.'), valuePath });
        }
      }
    }
  }
  bind(definition.fields || [], [], [definition.key]);
  return {
    nodes: [...nodes.values()],
    edges: flows.flatMap((flow: any) =>
      edgesBetween((flow.children || []).filter((child: any) => child.kind === 'flow')),
    ),
    root: definition.key,
    scope: definition.key,
  };
}

/** A control-flow projection, not an executable Task or a second workflow DSL. */
function loopGraph(owner: any, nodes: any[], edges: any[]) {
  if (!owner?.loop_body) return { nodes, edges };
  const definition = (node: any) => node.definitionKey || node.definition_key || node.task_run_id;
  // Every phase of the native loop is reusable, including the verification
  // before its decision. Keep only its latest invocation in this canvas.
  const latest = new Map<string, any>(),
    counts = new Map<string, number>();
  for (const node of [...nodes].sort(
    (a, b) =>
      (a.iteration ?? -1) - (b.iteration ?? -1) || (a.created || '').localeCompare(b.created || ''),
  )) {
    latest.set(definition(node), node);
    counts.set(definition(node), (counts.get(definition(node)) || 0) + 1);
  }
  const body = latest.get(owner.loop_body);
  if (!body) return { nodes, edges };
  const decision = owner.task_run_id || owner.id || owner.key;
  const condition = decision + '::condition';
  const exit = decision + '::exit';
  const before = [...latest.values()].filter((node) => node !== body);
  const beforeIds = new Set(before.map((node) => node.task_run_id));
  const folded = new Map(
    nodes.map((node) => [node.task_run_id, latest.get(definition(node)).task_run_id]),
  );
  const prefix = [
    ...new Map(
      edges
        .map((edge) => ({
          ...edge,
          source: folded.get(edge.source),
          target: folded.get(edge.target),
        }))
        .filter(
          (edge) =>
            edge.source !== edge.target && beforeIds.has(edge.source) && beforeIds.has(edge.target),
        )
        .map((edge) => [edge.source + '>' + edge.target, edge]),
    ).values(),
  ];
  const hasNext = new Set(prefix.map((edge) => edge.source));
  const inputs = before.filter((node) => !hasNext.has(node.task_run_id));
  const hasPrevious = new Set(prefix.map((edge) => edge.target));
  const entries = before.filter((node) => !hasPrevious.has(node.task_run_id));
  return {
    nodes: [
      ...before,
      { ...body, iteration_count: counts.get(owner.loop_body) },
      {
        kind: 'condition',
        task_run_id: condition,
        title_key: 'workflows.stopCondition',
        loop_until_key: owner.loop_until_key,
        progress: owner.progress || [],
        icon: 'alt_route',
      },
      { kind: 'exit', task_run_id: exit, title_key: 'workflows.loopExit', icon: 'flag' },
    ],
    edges: [
      ...prefix,
      ...inputs.map((node) => ({ source: node.task_run_id, target: condition })),
      {
        source: condition,
        target: body.task_run_id,
        sourceHandle: 'continue',
        targetHandle: 'top',
        label_key: 'workflows.continueLoop',
      },
      ...(entries.length
        ? entries.map((node) => ({
            source: body.task_run_id,
            target: node.task_run_id,
            sourceHandle: 'right',
            targetHandle: 'top',
            loop: true,
            label_key: 'workflows.recheck',
          }))
        : [
            {
              source: body.task_run_id,
              target: condition,
              sourceHandle: 'right',
              targetHandle: 'return',
              loop: true,
              label_key: 'workflows.recheck',
            },
          ]),
      { source: condition, target: exit, label_key: 'workflows.exitLoop' },
    ],
    loop: {
      condition,
      body: body.task_run_id,
      exit,
      initial: before.map((node) => node.task_run_id),
    },
  };
}

/** Expand all composite flows into native canvas groups, retaining scope edges. */
export function projectWorkflowPlan(plan: any) {
  const root = plan.nodes.find((node: any) => node.key === plan.root);
  if (!root) return { nodes: [], edges: [], groups: [], scope: '' };
  const byKey = new Map<string, any>(plan.nodes.map((node: any) => [node.key, node]));
  const children = byScope<any>(plan.nodes, (node) => node.scope_id);
  const edges = byScope<any>(plan.edges, (edge) => byKey.get(edge.source)?.scope_id);
  return groupedGraph(root, (key) => children.get(key) || [], (owner) =>
    edges.get(owner.task_run_id) || []);
}

function groupedGraph(
  root: any,
  childrenOf: (key: string) => any[],
  edgesOf: (owner: any, children: any[]) => any[],
) {
  const nodes: any[] = [],
    edges: any[] = [],
    groups: any[] = [];
  const drawRoot =
    !childrenOf(root.task_run_id).length || !!root.fields?.length || !!root.loop_body;
  function expand(owner: any, parent: string | null, depth: number, draw = true) {
    const children = childrenOf(owner.task_run_id);
    if (!children.length && !owner.parallel_region) {
      nodes.push({ ...owner, parent_id: parent });
      return;
    }
    const chart: any = loopGraph(owner, children, edgesOf(owner, children));
    const group = {
      ...owner,
      parent_id: parent,
      is_group: true,
      group_children: chart.nodes.map((node: any) => node.task_run_id),
    };
    if (draw) nodes.push(group);
    groups.push({
      id: owner.task_run_id,
      drawn: draw,
      depth,
      nodes: group.group_children,
      edges: chart.edges,
      loop: chart.loop,
      parallel: owner.parallel_region,
    });
    edges.push(...chart.edges.map((edge: any) => ({ ...edge, group_id: owner.task_run_id })));
    const childDepth = owner.parallel_region ? depth : depth + 1;
    for (const child of chart.nodes) {
      if (child.kind === 'flow') expand(child, draw ? owner.task_run_id : parent, childDepth);
      else nodes.push({ ...child, parent_id: draw ? owner.task_run_id : parent });
    }
  }
  expand(root, null, 0, drawRoot);
  return { nodes, edges, groups, scope: root.task_run_id, root: root.task_run_id };
}

/** Project the preview topology onto the selected native flow invocation. */
export function runtimeWorkflowGraph(graph: any, scope: string, definition: any = {}) {
  if (!scope) return { nodes: [], edges: [], groups: [], scope: '' };
  const root = (graph.scopes || []).find((item: any) => item.id === scope);
  const selectedDefinition =
    scope === graph.root || scope === definition.key
      ? definition
      : workflowDefinitions([definition]).find((item: any) => item.key === root?.definition_key);
  if (!selectedDefinition?.key) return observedWorkflowGraph(graph, scope, definition);

  const plan = workflowPlan(selectedDefinition);
  const members = byScope<any>(graph.nodes || [], (node) => node.scope_id);
  const invocations = (owner: string | undefined, definitionKey: string) =>
    (members.get(owner || '') || []).filter((node) => node.definition_key === definitionKey);
  const byCreation = (a: any, b: any) =>
    (a.created || a.start_time || '').localeCompare(b.created || b.start_time || '');
  const latest = (owner: string | undefined, key: string) =>
    invocations(owner, key).sort(byCreation).at(-1);
  const templates = new Map<string, any>(plan.nodes.map((node: any) => [node.key, node]));
  const templateEdges = byScope(plan.edges, (edge) => templates.get(edge.source).scope_id);
  const scopes = new Map<string, any>((graph.scopes || []).map((item: any) => [item.id, item]));
  const branchOrder = new Intl.Collator(undefined, { numeric: true });
  const nodes: any[] = [];
  const edges: any[] = [];
  function observe(node: any, scopeId: string, instance = '', record?: any, branchName?: string) {
    const id = (key: string) => instance ? key + '::' + instance : key;
    const key = id(node.key);
    const owner = record?.child_flow_run_id || record?.id;
    // A new FlowRun owns a new set of TaskRuns. Never borrow missing children
    // or their progress from an earlier invocation of the same definition.
    const tasks = node.task_graph.nodes.map((task: any) => {
      const observation = latest(owner, task.definitionKey);
      return {
        ...task,
        ...observation,
        state_type: observation?.state_type || 'NOT_STARTED',
        progress: observation?.progress || [],
        task_run_id: id(task.key),
        native_task_run_id: observation?.task_run_id,
      };
    });
    nodes.push({
      ...node,
      ...record,
      ...(branchName ? { title: branchName, title_key: undefined } : {}),
      task_run_id: key,
      key,
      scope_id: scopeId,
      state_type: record?.state_type || 'NOT_STARTED',
      progress: record?.progress || [],
      runtime_scope: owner,
      task_graph: {
        nodes: tasks,
        edges: node.task_graph.edges.map((edge: any) =>
          ({ ...edge, source: id(edge.source), target: id(edge.target) })),
      },
    });
    for (const edge of templateEdges.get(node.key) || [])
      edges.push({ ...edge, source: id(edge.source), target: id(edge.target) });
    for (const childKey of node.flow_children) {
      const child = templates.get(childKey);
      if (!child.parallel_branch) {
        observe(child, key, instance, latest(owner, child.definitionKey));
        continue;
      }
      // The slot is stable before and after fan-out. Each native invocation owns
      // a separate copy of the template and only its own child runs and artifacts.
      const region = id(childKey);
      const branches = invocations(owner, child.definitionKey)
        .filter((run) => run.kind === 'flow' && run.child_flow_run_id)
        .map((run) => ({ run, name: scopes.get(run.child_flow_run_id)?.name || run.title }))
        .sort((a, b) => branchOrder.compare(a.name || '', b.name || '') || byCreation(a.run, b.run));
      nodes.push({
        key: region, task_run_id: region, scope_id: key, kind: 'flow',
        definitionKey: child.definitionKey, title_key: 'workflows.parallelRegion',
        icon: 'call_split', parallel_region: true, branch_count: branches.length,
        state_type: branches.length ? undefined : 'NOT_STARTED',
      });
      for (const branch of branches)
        observe(child, region, branch.run.task_run_id, branch.run, branch.name);
    }
  }
  observe(templates.get(plan.root), '', '', root);
  return { ...projectWorkflowPlan({ ...plan, nodes, edges }), scope };
}

/** Unavailable definitions (for example removed custom flows) retain native history. */
function observedWorkflowGraph(graph: any, scope: string, definition: any) {
  const members = (id: string) => (graph.nodes || []).filter((node: any) => node.scope_id === id);
  const tasks = (id: string) => {
    const nodes = members(id).filter((node: any) => node.kind !== 'flow');
    const ids = new Set(nodes.map((node: any) => node.task_run_id));
    return {
      nodes,
      edges: (graph.edges || []).filter(
        (edge: any) => ids.has(edge.source) && ids.has(edge.target),
      ),
    };
  };
  const root = (graph.scopes || []).find((item: any) => item.id === scope) || definition;
  const all = new Map<string, any>();
  const collect = (owner: any) => {
    const key = owner.child_flow_run_id || owner.task_run_id;
    const childFlows = members(key).filter((node: any) => node.kind === 'flow');
    const current = {
      ...owner,
      kind: 'flow',
      flow_children: childFlows.map((node: any) => node.task_run_id),
      task_graph: tasks(key),
      runtime_scope: key,
    };
    all.set(current.task_run_id, current);
    childFlows.forEach(collect);
  };
  collect({ ...root, task_run_id: scope || 'workflow' });
  const result = groupedGraph(
    all.get(scope || 'workflow'),
    (key) => all.get(key).flow_children.map((id: string) => all.get(id)),
    (owner, children) => {
      const ids = new Set(children.map((node) => node.task_run_id));
      return (graph.edges || []).filter(
        (edge: any) => ids.has(edge.source) && ids.has(edge.target),
      );
    },
  );
  return { ...result, scope };
}

export function parameterOptions(field: any, options: Record<string, any[]>) {
  if (field.widget === 'recipe' && field.experiment_role) {
    const bound = (options['bound_recipe'] || []).filter(
      (option) => option.role === field.experiment_role,
    );
    if (bound.length) return bound;
  }
  return (options[field.widget] || []).filter(
    (option) =>
      field.widget !== 'recipe' || !field.recipe_purpose || option.purpose === field.recipe_purpose,
  );
}

export function modelValues(fields: any[], values: any, prefix = ''): Record<string, any> {
  const result: Record<string, any> = {};
  for (const field of fields) {
    const path = prefix + field.key;
    if (field.fields && values?.[field.key] != null)
      Object.assign(result, modelValues(field.fields, values[field.key], path + '.'));
    if (field.widget === 'model') result[path] = values?.[field.key];
  }
  return result;
}

function defaultModel(field: any, models: any[]) {
  const preferred = models.find((model) => model.value === field.suggest);
  return preferred?.value ?? models[field.model_index ?? 0]?.value ?? null;
}

export function updateModelDefaults(
  fields: any[],
  values: any,
  before: any[],
  after: any[],
  explicit = new Set<string>(),
  prefix = '',
) {
  for (const field of fields) {
    const path = prefix + field.key;
    if (field.fields && values[field.key] != null)
      updateModelDefaults(field.fields, values[field.key], before, after, explicit, path + '.');
    if (field.widget === 'model' && !explicit.has(path)) {
      const previous = defaultModel(field, before);
      if (values[field.key] == null || values[field.key] === previous)
        values[field.key] = defaultModel(field, after);
    }
  }
}

export function defaultParameters(
  fields: any[],
  models: any[] = [],
  services: any[] = [],
  supplied: any = {},
  options: Record<string, any[]> = {},
) {
  return Object.fromEntries(
    fields.map((field) => {
      let value =
        field.key in supplied
          ? structuredClone(supplied[field.key])
          : 'default' in field
            ? structuredClone(field.default)
            : null;
      if (field.type === 'object' && field.fields)
        value = defaultParameters(field.fields, models, services, value || {}, options);
      if (value == null)
        value = field.widget === 'model' ? defaultModel(field, models) : field.suggest ?? null;
      const choices = parameterOptions(field, options);
      if (value == null && choices.length) value = choices[0].value;
      if (value == null && field.widget === 'service' && !field.nullable)
        value = services[0]?.value ?? null;
      if (value == null && !field.nullable && !('default' in field)) {
        if (field.enum) value = field.enum[0];
        else if (field.type === 'boolean') value = false;
        else if (field.type === 'array') value = [];
        else if (field.type === 'string') value = '';
      }
      return [field.key, value];
    }),
  );
}
