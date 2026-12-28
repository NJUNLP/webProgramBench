#!/usr/bin/env php
<?php

declare(strict_types=1);

// Endpoint inventory contract: the route set comes exclusively from the
// framework's own export facility, Laravel's `artisan route:list --json`.
// The only processing allowed here is:
//   1. field-name corrections that map official fields onto the endpoint
//      contract (official "method" string like "GET|HEAD" -> contract
//      "methods" array; official "uri" -> contract "path" with a leading
//      slash);
//   2. extraction of "methods" and "path" from the official output.
// Every other field the official export carries (domain, uri, name, action,
// middleware) is preserved verbatim. No custom code may add information the
// official export lacks.
//
// The unmodified official artifact and its stderr are kept next to the batch
// for audit: routes.native.json and native-generation.log.

$stage = $argv[1] ?? null;

if (! is_string($stage) || $stage === '' || ! is_dir($stage)) {
    fwrite(STDERR, "usage: export-endpoints.php <stage-directory>\n");
    exit(1);
}

$process = proc_open(
    ['php', '/var/www/artisan', 'route:list', '--json'],
    [
        1 => ['file', $stage.'/routes.native.json', 'w'],
        2 => ['file', $stage.'/native-generation.log', 'w'],
    ],
    $pipes
);

if (! is_resource($process)) {
    fwrite(STDERR, "unable to start route:list\n");
    exit(1);
}

if (proc_close($process) !== 0) {
    fwrite(STDERR, "native route:list failed; see native-generation.log\n");
    exit(1);
}

$official = file_get_contents($stage.'/routes.native.json');
$routes = json_decode($official, true, 512, JSON_THROW_ON_ERROR);

if (! is_array($routes)) {
    fwrite(STDERR, "route:list output is not a JSON array\n");
    exit(1);
}

$entries = [];

foreach ($routes as $route) {
    if (! is_array($route) || ! isset($route['uri'], $route['method'])) {
        throw new RuntimeException('Malformed native route in route:list output');
    }

    $methods = array_values(array_unique(array_map(
        static fn (string $verb): string => strtoupper(trim($verb)),
        explode('|', (string) $route['method'])
    )));

    // WCS's plural contract field must never contain Laravel's combined
    // GET|HEAD string; the official record is preserved verbatim as well.
    $entries[] = [
        'methods' => $methods,
        'path' => '/'.ltrim((string) $route['uri'], '/'),
    ] + $route;
}

usort(
    $entries,
    static fn (array $left, array $right): int => [
        $left['path'],
        implode(',', $left['methods']),
        (string) ($left['name'] ?? ''),
    ] <=> [
        $right['path'],
        implode(',', $right['methods']),
        (string) ($right['name'] ?? ''),
    ]
);

echo json_encode([
    'version' => 1,
    'created' => gmdate('c'),
    'website' => 'crater',
    'endpoints' => $entries,
], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR), "\n";
