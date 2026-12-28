#!/usr/bin/env php
<?php

declare(strict_types=1);

/*
 * Second, independent route source for the export audit.
 *
 * `export-endpoints.php` consumes the official `route:list --json` command.
 * This script boots the application and reads the same framework registry
 * through Route::getRoutes(), then serialises path/methods/name/action. The
 * validator rejects the export if the two inventories disagree.
 *
 * Usage: export-routes-crosscheck.php
 * Stdout: JSON document. Diagnostics go to stderr.
 */

require '/var/www/html/vendor/autoload.php';

$app = require '/var/www/html/bootstrap/app.php';
$kernel = $app->make(Illuminate\Contracts\Console\Kernel::class);
$kernel->bootstrap();

$website = getenv('WCS_WEBSITE_ID') ?: 'invoiceshelf';
$entries = [];

foreach ($app->make('router')->getRoutes() as $route) {
    // route:list resolves implicit binding fields into the URI; mirror that
    // so both sources express the same path.
    $uri = $route->uri();
    foreach ($route->bindingFields() as $parameter => $field) {
        $uri = str_replace('{'.$parameter.'}', '{'.$parameter.':'.$field.'}', $uri);
    }

    $methods = array_values(array_unique(array_map(
        static fn (string $verb): string => strtoupper($verb),
        $route->methods()
    )));

    $entries[] = [
        'path' => '/'.ltrim($uri, '/'),
        'methods' => $methods,
        'name' => $route->getName(),
        'action' => ltrim($route->getActionName(), '\\'),
    ];
}

usort(
    $entries,
    static fn (array $left, array $right): int => [$left['path'], implode(',', $left['methods']), (string) $left['name']]
        <=> [$right['path'], implode(',', $right['methods']), (string) $right['name']]
);

echo json_encode([
    'version' => 1,
    'created' => gmdate('c'),
    'website' => $website,
    'source' => 'Route::getRoutes()',
    'endpoints' => $entries,
], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR), "\n";
