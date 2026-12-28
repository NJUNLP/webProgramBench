#!/usr/bin/env php
<?php

declare(strict_types=1);

// Endpoint inventory contract: the route set comes exclusively from the
// framework's own registry (Illuminate\Routing\Router::getRoutes()). Laravel
// 5.5 has no `route:list --json`, so this script bootstraps the console kernel
// and reads the same Route objects the framework dispatches with.
// No custom code adds information the registry lacks; fields absent from the
// registry are simply absent. Contract fields `path`/`methods` are derived
// from native `uri`/`methods`.

// Present a web front-controller path so Helper::getSubdirectory() derives the
// same prefix a browser request would, even when APP_URL is not yet configured.
$_SERVER['SCRIPT_NAME'] = '/index.php';
$_SERVER['PHP_SELF'] = '/index.php';
$_SERVER['SCRIPT_FILENAME'] = '/var/www/html/public/index.php';

require '/var/www/html/vendor/autoload.php';

$app = require '/var/www/html/bootstrap/app.php';
$kernel = $app->make(Illuminate\Contracts\Console\Kernel::class);
$kernel->bootstrap();

// Keep the native action metadata as-is, without inventing handler or
// permission information the registry does not contain.
$scalar_metadata = static function (array $action): array {
    $out = [];
    foreach ($action as $key => $value) {
        if (is_scalar($value) || $value === null) {
            $out[$key] = $value;
        } elseif (is_array($value)) {
            $out[$key] = array_values(array_filter($value, 'is_scalar'));
        } else {
            $out[$key] = '[' . gettype($value) . ']';
        }
    }
    return $out;
};

$entries = [];
foreach ($app->make('router')->getRoutes() as $route) {
    $entries[] = [
        'path' => '/' . ltrim((string) $route->uri(), '/'),
        'methods' => array_values(array_unique(array_map('strtoupper', $route->methods()))),
        'name' => $route->getName(),
        'domain' => $route->domain(),
        'prefix' => $route->getPrefix(),
        'action' => $route->getActionName(),
        'middleware' => array_values($route->gatherMiddleware()),
        'action_metadata' => $scalar_metadata($route->getAction()),
    ];
}

usort(
    $entries,
    static fn (array $left, array $right): int => [$left['path'], implode(',', $left['methods']), (string) ($left['name'] ?? '')]
        <=> [$right['path'], implode(',', $right['methods']), (string) ($right['name'] ?? '')]
);

echo json_encode([
    'version' => 1,
    'created' => gmdate('c'),
    'website' => getenv('WCS_WEBSITE_ID') ?: 'freescout',
    'endpoints' => $entries,
], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR), "\n";
