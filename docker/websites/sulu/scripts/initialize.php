#!/usr/bin/env php
<?php

declare(strict_types=1);

/*
 * Idempotent seed for the Sulu startup administrator.
 *
 * The seed values live in input/provided_resource_values.json, which is also
 * the file exported for AutoTestSuite. Accounts are created with the native
 * security commands (sulu:security:role:create / sulu:security:user:create),
 * which build the Contact, UserRole and permission records through the real
 * Sulu model. A read-only existence check runs first because the native
 * commands return a non-zero status when the record already exists; existing
 * users are never modified, so a password/profile change made through the
 * administration survives restarts.
 */

const RESOURCE = 'Administrator account';
const ROLE_NAME = 'Administrator';
const ROLE_SYSTEM = 'Sulu';
const LOCALE = 'en';
const FIRST_NAME = 'Admin';
const LAST_NAME = 'User';

/**
 * @param list<string> $command
 */
function runCommand(array $command): void
{
    $descriptors = [
        0 => ['file', '/dev/null', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];

    $process = \proc_open($command, $descriptors, $pipes, '/app');
    if (!\is_resource($process)) {
        \fwrite(\STDERR, 'failed to start: ' . \implode(' ', $command) . "\n");
        exit(1);
    }

    $stdout = \stream_get_contents($pipes[1]);
    $stderr = \stream_get_contents($pipes[2]);
    \fclose($pipes[1]);
    \fclose($pipes[2]);
    $status = \proc_close($process);

    if ('' !== $stdout) {
        \fwrite(\STDOUT, $stdout);
    }
    if (0 !== $status) {
        if ('' !== $stderr) {
            \fwrite(\STDERR, $stderr);
        }
        \fwrite(
            \STDERR,
            \sprintf("command failed with exit code %d: %s\n", $status, \implode(' ', $command))
        );
        exit(1);
    }
}

$inputFile = '/opt/wcs/input/provided_resource_values.json';
$raw = @\file_get_contents($inputFile);
if (false === $raw) {
    \fwrite(\STDERR, 'cannot read ' . $inputFile . "\n");
    exit(1);
}

try {
    $document = \json_decode($raw, true, 512, \JSON_THROW_ON_ERROR);
} catch (\JsonException $exception) {
    \fwrite(\STDERR, 'invalid JSON in ' . $inputFile . ': ' . $exception->getMessage() . "\n");
    exit(1);
}

$values = $document['resources'][RESOURCE] ?? null;
if (!\is_array($values)) {
    \fwrite(\STDERR, \sprintf("missing resource \"%s\" in %s\n", RESOURCE, $inputFile));
    exit(1);
}

$username = $values['ADMIN_USERNAME'] ?? null;
$email = $values['ADMIN_EMAIL'] ?? null;
$password = $values['ADMIN_PASSWORD'] ?? null;
foreach (['ADMIN_USERNAME' => $username, 'ADMIN_EMAIL' => $email, 'ADMIN_PASSWORD' => $password] as $name => $value) {
    if (!\is_string($value) || '' === $value) {
        \fwrite(\STDERR, \sprintf("missing or invalid %s for resource \"%s\"\n", $name, RESOURCE));
        exit(1);
    }
}

$host = \getenv('PGHOST') ?: 'database';
$port = \getenv('PGPORT') ?: '5432';
$database = \getenv('PGDATABASE') ?: 'website';
$dbUser = \getenv('PGUSER') ?: 'website';
$dbPassword = \getenv('PGPASSWORD') ?: '';

try {
    $connection = new \PDO(
        \sprintf('pgsql:host=%s;port=%s;dbname=%s', $host, $port, $database),
        $dbUser,
        $dbPassword,
        [\PDO::ATTR_ERRMODE => \PDO::ERRMODE_EXCEPTION]
    );
} catch (\PDOException $exception) {
    \fwrite(\STDERR, 'cannot connect to PostgreSQL: ' . $exception->getMessage() . "\n");
    exit(1);
}

foreach (['se_roles', 'se_users'] as $table) {
    $exists = $connection
        ->query(\sprintf("SELECT to_regclass('public.%s')", $table))
        ->fetchColumn();
    if (null === $exists || false === $exists) {
        \fwrite(
            \STDERR,
            \sprintf("table \"%s\" is missing; sulu:build did not create the schema\n", $table)
        );
        exit(1);
    }
}

$roleStatement = $connection->prepare('SELECT id FROM se_roles WHERE name = :name LIMIT 1');
$roleStatement->execute(['name' => ROLE_NAME]);
$roleExists = false !== $roleStatement->fetchColumn();

$userStatement = $connection->prepare('SELECT id FROM se_users WHERE username = :username LIMIT 1');
$userStatement->execute(['username' => $username]);
$userExists = false !== $userStatement->fetchColumn();

if ($roleExists) {
    \fwrite(\STDOUT, \sprintf("role \"%s\" already exists, skipping\n", ROLE_NAME));
} else {
    runCommand([
        \PHP_BINARY,
        '/app/bin/adminconsole',
        'sulu:security:role:create',
        ROLE_NAME,
        ROLE_SYSTEM,
        '--no-interaction',
    ]);
}

if ($userExists) {
    \fwrite(
        \STDOUT,
        \sprintf("user \"%s\" already exists, keeping its stored profile and password\n", $username)
    );
    exit(0);
}

runCommand([
    \PHP_BINARY,
    '/app/bin/adminconsole',
    'sulu:security:user:create',
    $username,
    FIRST_NAME,
    LAST_NAME,
    $email,
    LOCALE,
    ROLE_NAME,
    $password,
    '--no-interaction',
]);

\fwrite(
    \STDOUT,
    \sprintf("created administrator \"%s\" with role \"%s\"\n", $username, ROLE_NAME)
);
