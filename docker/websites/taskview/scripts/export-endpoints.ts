/**
 * Endpoint export for TaskView (Express 4 native router registry).
 *
 * Enumeration: mounts the same `Routable` classes that App.initializeRoutes()
 * registers in api/src/App.ts and walks each Router's `stack`, the registry
 * Express itself uses for dispatch. No file names, decorators or handler names
 * are parsed to infer routes, so the inventory is the framework's own truth.
 *
 * Contract: `path` uses Express's native `:param` syntax; `methods` is the set
 * of verbs registered for that Route (as Express stores them). The mount and
 * the un-normalized Express route path are kept as native metadata. HEAD and
 * OPTIONS are not synthesized here — Express only exposes verbs that were
 * actually registered.
 *
 * stdout carries the JSON document only; diagnostics go to stderr.
 */
import type { Router } from 'express';

import routes from '../src/routes';

const WEBSITE_ID = 'taskview';

type Layer = {
    route?: { path: string; methods: Record<string, boolean> };
    name?: string;
    path?: string;
    handle?: { stack?: Layer[] };
};

function joinPath(prefix: string, routePath: string): string {
    const joined = `${prefix}/${routePath}`.replace(/\/{2,}/g, '/');
    const trimmed = joined.length > 1 ? joined.replace(/\/+$/, '') : joined;
    return trimmed === '' ? '/' : trimmed;
}

function collect(router: Router, mount: string, output: Array<Record<string, unknown>>): void {
    const stack = ((router as unknown as { stack?: Layer[] }).stack ?? []) as Layer[];
    for (const layer of stack) {
        if (layer.route) {
            const methods = Object.keys(layer.route.methods)
                .filter((method) => method !== '_all')
                .map((method) => method.toUpperCase())
                .sort();
            if (methods.length === 0) continue;
            output.push({
                methods,
                path: joinPath(mount, layer.route.path),
                mount,
                native_route_path: layer.route.path,
            });
            continue;
        }
        // A Router mounted on this Router (App uses flat mounts, but nested
        // routers are part of the native structure and must not be dropped).
        if (layer.name === 'router' && layer.handle?.stack) {
            const nested = joinPath(mount, layer.path ?? '');
            collect(layer.handle as unknown as Router, nested === '/' ? mount : nested, output);
        }
    }
}

function main(): void {
    const endpoints: Array<Record<string, unknown>> = [];

    for (const [mount, RoutableClass] of Object.entries(routes)) {
        const instance = new (RoutableClass as new () => { getRouter(): Router })();
        const router = instance.getRouter();
        // Routable.getRouter() returns the Router that App.initializeRoutes()
        // mounts on `mount`; its stack is the native registration list.
        collect(router, mount, endpoints);
    }

    const seen = new Set<string>();
    for (const endpoint of endpoints) {
        const key = `${endpoint.path} ${(endpoint.methods as string[]).join(',')}`;
        if (seen.has(key)) {
            throw new Error(`duplicate route in native registry: ${key}`);
        }
        seen.add(key);
    }

    endpoints.sort((left, right) => {
        const a = `${left.path} ${(left.methods as string[]).join(',')}`;
        const b = `${right.path} ${(right.methods as string[]).join(',')}`;
        return a.localeCompare(b);
    });

    process.stdout.write(
        `${JSON.stringify(
            {
                version: 1,
                created: new Date().toISOString(),
                website: WEBSITE_ID,
                source: 'Express 4 Router stacks registered by api/src/routes/index.ts',
                endpoints,
            },
            null,
            2
        )}\n`
    );
}

try {
    main();
} catch (error) {
    console.error(`[export-endpoints] failed: ${(error as Error).stack ?? String(error)}`);
    process.exit(1);
}
