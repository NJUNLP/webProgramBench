#!/usr/bin/env php
<?php

declare(strict_types=1);

/**
 * Endpoint inventory for the Sylius input bundle.
 *
 * The route set comes exclusively from Symfony's native `debug:router
 * --format=json`. The only normalisation applied here is the contract
 * correction of the official singular "method" field ("ANY" or "GET|POST")
 * into the plural "methods" array; every other native field is preserved
 * verbatim. API Platform's native OpenAPI export is collected next to it and
 * reconciled against the router registry as a second source of truth.
 *
 * Usage: export-endpoints.php <output-directory>
 */

const WCS_WEBSITE = 'sylius';
const WCS_CONTEXT_PATH = '/app';
const WCS_CONSOLE = '/app/bin/console';
const WCS_ALL_HTTP_METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];
const WCS_OPENAPI_METHODS = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'];

/**
 * @param string $log accumulates the native command transcripts
 *
 * @return array{0:int, 1:string, 2:string}
 */
function wcsRunNative(string $command, string &$log): array
{
    $descriptors = [
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];

    $process = proc_open($command, $descriptors, $pipes, WCS_CONTEXT_PATH);
    if (!is_resource($process)) {
        throw new RuntimeException(sprintf('Could not start native command: %s', $command));
    }

    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $exitCode = proc_close($process);

    $stdout = $stdout === false ? '' : $stdout;
    $stderr = $stderr === false ? '' : $stderr;
    // The full native documents are kept in their own files; the log keeps a
    // bounded diagnostic excerpt so it stays readable.
    $logStdout = strlen($stdout) > 4000 ? substr($stdout, 0, 4000) . "\n[truncated in log]\n" : $stdout;
    $logStderr = strlen($stderr) > 20000 ? substr($stderr, 0, 20000) . "\n[truncated in log]\n" : $stderr;

    $log .= sprintf(
        "### %s\n# exit code: %d\n--- stdout ---\n%s\n--- stderr ---\n%s\n\n",
        $command,
        $exitCode,
        $logStdout,
        $logStderr,
    );

    return [$exitCode, $stdout === false ? '' : $stdout, $stderr === false ? '' : $stderr];
}

function wcsCanonicalPath(string $path): string
{
    $canonical = preg_replace('/\{[^\/{}]+\}/', '{}', $path) ?? $path;

    return preg_replace('/:[A-Za-z_][A-Za-z0-9_]*/', '{}', $canonical) ?? $canonical;
}

/**
 * @param array<int, array<string, mixed>> $entries
 *
 * @return array<string, array<string, true>>
 */
function wcsRegistryIndex(array $entries): array
{
    $index = [];
    foreach ($entries as $entry) {
        $path = $entry['path'];
        foreach ($entry['methods'] as $method) {
            $index[wcsCanonicalPath($path)][strtoupper($method)] = true;
        }
    }

    return $index;
}

/**
 * @param array<string, mixed> $document
 *
 * @return array{operations:int, matched:int, unmatched:array<int, string>, undocumented:array<int, string>}
 */
function wcsReconcileOpenApi(array $document, array $entries): array
{
    $index = wcsRegistryIndex($entries);
    $matchedKeys = [];
    $operations = 0;
    $matched = 0;
    $unmatched = [];

    $globalServers = [];
    foreach (($document['servers'] ?? []) as $server) {
        if (is_array($server) && isset($server['url']) && is_string($server['url']) && str_starts_with($server['url'], '/')) {
            $globalServers[] = rtrim($server['url'], '/');
        }
    }

    foreach (($document['paths'] ?? []) as $path => $pathItem) {
        if (!is_string($path) || !is_array($pathItem)) {
            continue;
        }

        $servers = $globalServers;
        foreach (($pathItem['servers'] ?? []) as $server) {
            if (is_array($server) && isset($server['url']) && is_string($server['url']) && str_starts_with($server['url'], '/')) {
                $servers[] = rtrim($server['url'], '/');
            }
        }

        // API Platform may report operation templates without the Symfony
        // routing prefix (Sylius mounts the API under /api/v2). Try the
        // literal path, the documented servers and the known API prefix.
        $candidates = [wcsCanonicalPath($path)];
        foreach ($servers as $server) {
            $candidates[] = wcsCanonicalPath($server . '/' . ltrim($path, '/'));
        }
        if (!str_starts_with($path, '/api/v2/')) {
            $candidates[] = wcsCanonicalPath('/api/v2/' . ltrim($path, '/'));
        }
        $candidates = array_values(array_unique($candidates));

        foreach ($pathItem as $method => $operation) {
            $lowerMethod = strtolower((string) $method);
            if (!in_array($lowerMethod, WCS_OPENAPI_METHODS, true)) {
                continue;
            }

            ++$operations;
            $httpMethod = strtoupper($lowerMethod);
            $found = false;
            foreach ($candidates as $candidate) {
                if (isset($index[$candidate][$httpMethod])) {
                    $found = true;
                    $matchedKeys[$candidate][$httpMethod] = true;

                    break;
                }
            }

            if ($found) {
                ++$matched;
            } elseif (count($unmatched) < 100) {
                $unmatched[] = $httpMethod . ' ' . $path;
            }
        }
    }

    $undocumented = [];
    foreach ($index as $path => $methods) {
        foreach ($methods as $method => $_) {
            if (!isset($matchedKeys[$path][$method]) && count($undocumented) < 100) {
                $undocumented[] = $method . ' ' . $path;
            }
        }
    }

    return [
        'operations' => $operations,
        'matched' => $matched,
        'unmatched' => $unmatched,
        'undocumented' => $undocumented,
    ];
}

try {
    $outputDirectory = $argv[1] ?? null;
    if (!is_string($outputDirectory) || $outputDirectory === '') {
        fwrite(STDERR, "usage: export-endpoints.php <output-directory>\n");
        exit(2);
    }
    if (!is_dir($outputDirectory) && !mkdir($outputDirectory, 0777, true) && !is_dir($outputDirectory)) {
        throw new RuntimeException(sprintf('Could not create output directory "%s".', $outputDirectory));
    }

    $log = '';

    [$routerExit, $routerStdout] = wcsRunNative(
        'php ' . WCS_CONSOLE . ' debug:router --format=json --no-ansi',
        $log,
    );
    file_put_contents($outputDirectory . '/routes.native.json', $routerStdout);

    if ($routerExit !== 0 || trim($routerStdout) === '') {
        file_put_contents($outputDirectory . '/native-generation.log', $log);
        fwrite(STDERR, "debug:router produced no usable output\n");
        exit(1);
    }

    /** @var array<string, mixed> $routes */
    $routes = json_decode($routerStdout, true, 512, JSON_THROW_ON_ERROR);
    if (!is_array($routes)) {
        throw new RuntimeException('debug:router output is not a JSON object.');
    }

    $entries = [];
    foreach ($routes as $name => $route) {
        if (!is_array($route) || !isset($route['path']) || !is_string($route['path'])) {
            continue;
        }

        $officialMethod = strtoupper((string) ($route['method'] ?? 'ANY'));
        $methods = $officialMethod === 'ANY'
            ? WCS_ALL_HTTP_METHODS
            : array_values(array_unique(array_map('trim', explode('|', $officialMethod))));

        $entries[] = ['methods' => $methods, 'path' => $route['path'], 'name' => $name] + $route;
    }

    if ($entries === []) {
        throw new RuntimeException('debug:router returned no routes.');
    }

    usort(
        $entries,
        static fn (array $left, array $right): int => [$left['path'], implode(',', $left['methods']), $left['name']]
            <=> [$right['path'], implode(',', $right['methods']), $right['name']],
    );

    // Second native source: API Platform's own OpenAPI document. Different
    // API Platform releases accept slightly different option spellings, so try
    // the explicit JSON form and then the default invocation.
    $openApiDocument = null;
    $openApiCommands = [
        'php ' . WCS_CONSOLE . ' api:openapi:export --no-ansi',
        'php ' . WCS_CONSOLE . ' api:openapi:export --format=json --no-ansi',
    ];
    foreach ($openApiCommands as $openApiCommand) {
        [$openApiExit, $openApiStdout] = wcsRunNative($openApiCommand, $log);
        if ($openApiExit !== 0 || trim($openApiStdout) === '') {
            continue;
        }
        $decoded = json_decode($openApiStdout, true);
        if (is_array($decoded) && isset($decoded['paths']) && is_array($decoded['paths'])) {
            $openApiDocument = $decoded;
            file_put_contents($outputDirectory . '/openapi.raw.json', $openApiStdout);

            break;
        }
    }

    $coverage = $openApiDocument === null
        ? ['operations' => 0, 'matched' => 0, 'unmatched' => [], 'undocumented' => []]
        : wcsReconcileOpenApi($openApiDocument, $entries);

    $created = gmdate('c');
    $document = [
        'version' => 1,
        'created' => $created,
        'website' => WCS_WEBSITE,
        'source' => 'Symfony debug:router with API Platform OpenAPI cross-check',
        'endpoints' => $entries,
    ];

    file_put_contents(
        $outputDirectory . '/endpoints.raw.json',
        json_encode($document, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR) . "\n",
    );

    $routerOperations = 0;
    foreach ($entries as $entry) {
        $routerOperations += count($entry['methods']);
    }

    $coverageDocument = [
        'version' => 1,
        'created' => $created,
        'website' => WCS_WEBSITE,
        'source' => 'Symfony debug:router + API Platform OpenAPI export',
        'router_routes' => count($entries),
        'router_operations' => $routerOperations,
        'openapi_export_available' => $openApiDocument !== null,
        'openapi_operations' => $coverage['operations'],
        'openapi_matched_operations' => $coverage['matched'],
        'openapi_unmatched_operations' => $coverage['unmatched'],
        'runtime_operations_missing_from_openapi' => $coverage['undocumented'],
    ];

    file_put_contents(
        $outputDirectory . '/native-coverage.json',
        json_encode($coverageDocument, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT | JSON_THROW_ON_ERROR) . "\n",
    );
    file_put_contents($outputDirectory . '/native-generation.log', $log);

    if ($openApiDocument === null) {
        fwrite(STDERR, "warning: api:openapi:export is unavailable; router inventory was exported without OpenAPI reconciliation\n");
    }

    exit(0);
} catch (Throwable $exception) {
    fwrite(STDERR, sprintf("endpoint export failed: %s\n", $exception->getMessage()));
    exit(1);
}
