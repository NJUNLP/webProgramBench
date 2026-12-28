#!/usr/bin/env php
<?php

declare(strict_types=1);

/*
 * Export the native Laravel route inventory for the WCS input bundle.
 *
 * The route set comes exclusively from the framework's own command,
 * `php artisan route:list --json`. The exact output is kept verbatim as
 * routes.native.json (with its stderr in native-generation.log), and every
 * official field (domain, method, uri, name, action, middleware, path,
 * vendor) is preserved inside each entry's native_route object.
 *
 * The only normalisation is the WCS contract itself:
 *   - official "method" (for example "GET|HEAD") becomes a "methods" array;
 *   - official "uri" gains a leading slash to become "path".
 *
 * Usage: export-endpoints.php STAGE_DIR
 * Stdout: the raw (unfiltered) endpoint document. Nothing else is written to
 * stdout; diagnostics go to stderr.
 */

if ($argc !== 2) {
    fwrite(STDERR, "usage: export-endpoints.php STAGE_DIR\n");
    exit(2);
}

$stage = rtrim($argv[1], '/');
$website = getenv('WCS_WEBSITE_ID') ?: 'invoiceshelf';
$artisan = '/var/www/html/artisan';

$process = proc_open(
    [PHP_BINARY, $artisan, 'route:list', '--json'],
    [
        1 => ['file', $stage.'/routes.native.json', 'w'],
        2 => ['file', $stage.'/native-generation.log', 'w'],
    ],
    $pipes,
    '/var/www/html'
);

if (!is_resource($process)) {
    fwrite(STDERR, "could not start route:list\n");
    exit(1);
}

$status = proc_close($process);
if ($status !== 0) {
    fwrite(STDERR, "route:list exited with status {$status}; see routes.native.json and native-generation.log\n");
    exit(1);
}

$native = file_get_contents($stage.'/routes.native.json');
if (!is_string($native) || trim($native) === '') {
    fwrite(STDERR, "route:list produced no output\n");
    exit(1);
}

try {
    $routes = json_decode($native, true, 512, JSON_THROW_ON_ERROR);
} catch (JsonException $error) {
    fwrite(STDERR, "route:list output is not valid JSON: {$error->getMessage()}\n");
    exit(1);
}

if (!is_array($routes)) {
    fwrite(STDERR, "route:list output is not a JSON array\n");
    exit(1);
}

$entries = [];
foreach ($routes as $route) {
    if (!is_array($route) || !isset($route['uri'], $route['method'])) {
        fwrite(STDERR, "route:list returned a route without uri/method\n");
        exit(1);
    }

    $methods = array_values(array_unique(array_map(
        static fn (string $verb): string => strtoupper(trim($verb)),
        explode('|', (string) $route['method'])
    )));

    // The official record keeps its own "method" string and its "path" field
    // (the closure source location). Nesting it preserves both without
    // colliding with the contract's "path"/"methods".
    $entry = $route;
    unset($entry['method'], $entry['uri']);

    $entries[] = [
        'methods' => $methods,
        'path' => '/'.ltrim((string) $route['uri'], '/'),
        'native_route' => $route,
    ] + $entry;
}

usort(
    $entries,
    static fn (array $left, array $right): int => [$left['path'], implode(',', $left['methods']), (string) ($left['name'] ?? '')]
        <=> [$right['path'], implode(',', $right['methods']), (string) ($right['name'] ?? '')]
);

echo json_encode([
    'version' => 1,
    'created' => gmdate('c'),
    'website' => $website,
    'source' => 'php artisan route:list --json',
    'routes_native_file' => 'routes.native.json',
    'endpoints' => $entries,
], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR), "\n";
