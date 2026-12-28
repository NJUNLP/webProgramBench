#!/usr/bin/env php
<?php

declare(strict_types=1);

/*
 * Headless InvoiceShelf installation for the WCS experiment.
 *
 * The account values come from the adapter's single source of truth,
 * /opt/wcs/input/provided_resource_values.json; the first company's fixed
 * attributes (name and currency) come from /opt/wcs/input/initial_rsg.json.
 * Nothing else is seeded, and no password is duplicated in compose.
 *
 * The actual work is delegated to the application's native command
 * `invoiceshelf:install`, which migrates the database, seeds currencies and
 * countries, creates the super administrator and the first company with its
 * owner/preset roles, payment methods, units and settings, and marks the
 * installation complete. The command checks InstallationState itself, so
 * running this script on every container start is a no-op once installed.
 */

const ARTISAN = '/var/www/html/artisan';

function fail(string $message): never
{
    fwrite(STDERR, "[wcs-install] ERROR: {$message}\n");
    exit(1);
}

function readJson(string $path): array
{
    if (!is_file($path) || !is_readable($path)) {
        fail("missing {$path}");
    }

    try {
        $document = json_decode((string) file_get_contents($path), true, 512, JSON_THROW_ON_ERROR);
    } catch (JsonException $error) {
        fail("{$path} is not valid JSON: {$error->getMessage()}");
    }

    if (!is_array($document)) {
        fail("{$path} is not a JSON object");
    }

    return $document;
}

function rsgAttribute(array $document, string $nodeId, string $attribute): string
{
    foreach ($document['data']['nodes'] ?? [] as $node) {
        if (($node['id'] ?? null) !== $nodeId) {
            continue;
        }

        $value = $node['attributes'][$attribute]['value'] ?? null;
        if (!is_string($value) || $value === '') {
            fail("initial_rsg.json node {$nodeId} has no string attribute {$attribute}");
        }

        return $value;
    }

    fail("initial_rsg.json has no node {$nodeId}");
}

$inputDir = getenv('WCS_INPUT_DIR') ?: '/opt/wcs/input';

$valuesDocument = readJson($inputDir.'/provided_resource_values.json');
$values = $valuesDocument['resources']['InitialAdminAccount'] ?? null;
if (!is_array($values)) {
    fail('provided_resource_values.json has no InitialAdminAccount resource');
}

$email = $values['INITIAL_ADMIN_EMAIL'] ?? null;
$password = $values['INITIAL_ADMIN_PASSWORD'] ?? null;
if (!is_string($email) || $email === '') {
    fail('provided_resource_values.json has no INITIAL_ADMIN_EMAIL');
}
if (!is_string($password) || $password === '') {
    fail('provided_resource_values.json has no INITIAL_ADMIN_PASSWORD');
}

$rsg = readJson($inputDir.'/initial_rsg.json');
$companyName = rsgAttribute($rsg, 'InitialCompany', 'name');
$currency = rsgAttribute($rsg, 'InitialCompany', 'currency');

// Fixed installation constants that are documented in the site guide. They
// are not user-provided variables, so they are not part of the input bundle.
$adminName = 'Administrator';
$timezone = 'UTC';
$language = 'en';

$command = [
    PHP_BINARY,
    ARTISAN,
    'invoiceshelf:install',
    '--admin-email='.$email,
    '--admin-password='.$password,
    '--admin-name='.$adminName,
    '--company='.$companyName,
    '--currency='.$currency,
    '--timezone='.$timezone,
    '--language='.$language,
    '--no-interaction',
];

$process = proc_open($command, [
    0 => ['file', '/dev/null', 'r'],
    1 => STDOUT,
    2 => STDERR,
], $pipes, '/var/www/html');

if (!is_resource($process)) {
    fail('could not start artisan invoiceshelf:install');
}

$status = proc_close($process);
if ($status !== 0) {
    fail("artisan invoiceshelf:install exited with status {$status}");
}
