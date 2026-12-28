#!/usr/bin/env php
<?php

declare(strict_types=1);

// stdout carries only the JSON contract document; any runtime diagnostics
// from this script must go to stderr so a warning can never corrupt it.
\ini_set('display_errors', 'stderr');

/*
 * Endpoint inventory for the Sulu test application.
 *
 * Sulu runs two Symfony kernel contexts with mutually exclusive route files
 * (config/routes/*_admin.yaml vs config/routes/*_website.yaml): the admin
 * context exposes the administration SPA and all /admin APIs, the website
 * context exposes the portal routes plus the CMF dynamic page router. The
 * route set therefore comes exclusively from the framework's own export
 * facility, `debug:router --format=json`, run once per context.
 *
 * The only processing allowed here is:
 *   1. field-name corrections mapping official fields onto the endpoint
 *      contract (route name key -> "name"; official singular "method" ->
 *      contract plural "methods" array, with Symfony's "ANY" expanded to the
 *      verbs the contract supports);
 *   2. merging the two context dumps and dropping exact path+methods
 *      duplicates (shared framework routes are registered in both contexts);
 *   3. extraction of "methods" and "path" for the contract.
 *
 * Every other field the official export carries (pathRegex, host, hostRegex,
 * scheme, method, class, defaults, requirements, options, condition) is
 * preserved verbatim: the flat fields are copied onto the entry, and the
 * complete official record (including its singular "method") is kept under
 * "native_route". No custom code adds information the official export lacks.
 *
 * The official singular "method" is kept only inside "native_route", never at
 * the top level: Symfony reports "ANY" or combined "GET|POST" there, while the
 * consumer expands "method" and "methods" together, so a top-level value would
 * turn into bogus HTTP verb entries downstream. This mirrors the established
 * Laravel adapter contract.
 *
 * The two raw dumps are written next to the merged document for audit. Only
 * the merged document is printed on stdout; diagnostics go to stderr.
 */

const UNRESTRICTED_HTTP_METHODS = [
    'GET',
    'POST',
    'PUT',
    'PATCH',
    'DELETE',
    'HEAD',
    'OPTIONS',
];

/**
 * @return array{0: string, 1: string} stdout, stderr
 */
function runRouterDump(string $console): array
{
    $command = [\PHP_BINARY, $console, 'debug:router', '--format=json'];
    $descriptors = [
        0 => ['file', '/dev/null', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];

    $process = \proc_open($command, $descriptors, $pipes, '/app');
    if (!\is_resource($process)) {
        \fwrite(\STDERR, 'failed to start ' . \implode(' ', $command) . "\n");
        exit(1);
    }

    $stdout = \stream_get_contents($pipes[1]);
    $stderr = \stream_get_contents($pipes[2]);
    \fclose($pipes[1]);
    \fclose($pipes[2]);
    $status = \proc_close($process);

    if ('' !== $stderr) {
        \fwrite(\STDERR, $stderr);
    }
    if (0 !== $status) {
        \fwrite(
            \STDERR,
            \sprintf("%s exited with code %d\n", \implode(' ', $command), $status)
        );
        exit(1);
    }
    if (!\is_string($stdout) || '' === \trim($stdout)) {
        \fwrite(\STDERR, \implode(' ', $command) . " produced no output\n");
        exit(1);
    }

    return [$stdout, $stderr];
}

/**
 * @return list<string>
 */
function extractMethods(array $route): array
{
    $official = $route['methods'] ?? $route['method'] ?? null;

    if (\is_array($official)) {
        $methods = [];
        foreach ($official as $method) {
            if (\is_string($method) && '' !== \trim($method)) {
                $methods[] = \strtoupper(\trim($method));
            }
        }
        $methods = \array_values(\array_unique($methods));

        return [] === $methods ? UNRESTRICTED_HTTP_METHODS : $methods;
    }

    if (\is_string($official)) {
        $official = \strtoupper(\trim($official));
        if ('' === $official || 'ANY' === $official) {
            return UNRESTRICTED_HTTP_METHODS;
        }

        return \array_values(\array_unique(\array_map('trim', \explode('|', $official))));
    }

    // A Symfony route without methods accepts every verb; debug:router reports
    // that as "ANY". A missing field is treated the same way.
    return UNRESTRICTED_HTTP_METHODS;
}

/**
 * @return list<array{name: string, route: array}>
 */
function decodeRoutes(string $json, string $source): array
{
    try {
        $decoded = \json_decode($json, true, 512, \JSON_THROW_ON_ERROR);
    } catch (\JsonException $exception) {
        \fwrite(\STDERR, $source . ' output is not valid JSON: ' . $exception->getMessage() . "\n");
        exit(1);
    }

    if (!\is_array($decoded)) {
        \fwrite(\STDERR, $source . ' output is not a JSON object or array' . "\n");
        exit(1);
    }

    $routes = [];
    $isList = \array_is_list($decoded);
    foreach ($decoded as $key => $route) {
        $name = $isList ? (string) ($route['name'] ?? '') : (string) $key;
        if (!\is_array($route) || !isset($route['path']) || !\is_string($route['path'])) {
            \fwrite(\STDERR, \sprintf('%s output has a route without a string path (%s)', $source, $name) . "\n");
            exit(1);
        }
        $routes[] = ['name' => $name, 'route' => $route];
    }

    if ([] === $routes) {
        \fwrite(\STDERR, $source . ' output contains no routes' . "\n");
        exit(1);
    }

    return $routes;
}

/**
 * @param list<array> $entries
 * @return list<array>
 */
function mergeEntries(array $entries): array
{
    $merged = [];
    foreach ($entries as $entry) {
        // Endpoint identity is path + allowed verbs. Routes shared by both
        // contexts (for example FOSJsRouting) are registered twice with the
        // same path and methods; keep the first record, which comes from the
        // admin context dump.
        $key = $entry['path'] . "\0" . \implode(',', $entry['methods']);
        if (!isset($merged[$key])) {
            $merged[$key] = $entry;
        }
    }

    return \array_values($merged);
}

$outputDirectory = $argv[1] ?? '/exports';
if (!\is_dir($outputDirectory) && !@\mkdir($outputDirectory, 0777, true) && !\is_dir($outputDirectory)) {
    \fwrite(\STDERR, 'cannot create output directory ' . $outputDirectory . "\n");
    exit(1);
}

[$adminDump] = runRouterDump('/app/bin/adminconsole');
[$websiteDump] = runRouterDump('/app/bin/websiteconsole');

if (false === \file_put_contents($outputDirectory . '/routes.admin.native.json', $adminDump)) {
    \fwrite(\STDERR, 'cannot write routes.admin.native.json' . "\n");
    exit(1);
}
if (false === \file_put_contents($outputDirectory . '/routes.website.native.json', $websiteDump)) {
    \fwrite(\STDERR, 'cannot write routes.website.native.json' . "\n");
    exit(1);
}

/**
 * Build one contract entry. The official route record is preserved under
 * "native_route"; its flat copy omits the singular "method" so the consumer
 * cannot combine "ANY"/"GET|POST" with the expanded "methods" list.
 *
 * @param array{name: string, route: array} $item
 * @return array
 */
function buildEntry(array $item): array
{
    $native = $item['route'];
    unset($native['method']);

    return [
        'methods' => extractMethods($item['route']),
        'path' => $item['route']['path'],
        'name' => $item['name'],
        'native_route' => $item['route'],
    ] + $native;
}

$entries = [];
foreach (decodeRoutes($adminDump, 'admin context') as $item) {
    $entries[] = buildEntry($item);
}
foreach (decodeRoutes($websiteDump, 'website context') as $item) {
    $entries[] = buildEntry($item);
}

$entries = mergeEntries($entries);
\usort(
    $entries,
    static fn (array $left, array $right): int => [
        $left['path'],
        \implode(',', $left['methods']),
        $left['name'],
    ] <=> [
        $right['path'],
        \implode(',', $right['methods']),
        $right['name'],
    ]
);

$website = \getenv('WCS_WEBSITE_ID') ?: 'sulu';
echo \json_encode([
    'version' => 1,
    'created' => \gmdate('c'),
    'website' => $website,
    'endpoints' => $entries,
], \JSON_UNESCAPED_SLASHES | \JSON_UNESCAPED_UNICODE | \JSON_PRETTY_PRINT | \JSON_THROW_ON_ERROR), "\n";
