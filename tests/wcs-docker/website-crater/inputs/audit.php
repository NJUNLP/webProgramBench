<?php

// Keep stdout machine-readable even when the framework emits diagnostics.
ini_set('display_errors', '0');

// Second route fact source: the framework's own RouteCollection, without the
// artisan route:list formatting layer.
require '/var/www/vendor/autoload.php';

$app = require '/var/www/bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();

$rows = [];

foreach (Illuminate\Support\Facades\Route::getRoutes() as $route) {
    $rows[] = [
        'uri' => $route->uri(),
        'methods' => $route->methods(),
        'action' => $route->getActionName(),
    ];
}

echo json_encode($rows, JSON_THROW_ON_ERROR);
