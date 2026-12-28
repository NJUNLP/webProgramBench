#!/usr/bin/env php
<?php

declare(strict_types=1);

// Target-side assertions use the application's native PDO driver. The scene
// separately verifies the shared SQLAlchemy/psycopg2 runtime in ground.

$mode = $argv[1] ?? 'business';
$marker = 'wcs-adaptation-record';
$owner = 'owner@mail.test';
$member = 'member1@mail.test';

$pdo = new PDO(
    sprintf(
        'pgsql:host=%s;port=%s;dbname=%s',
        getenv('DB_HOST') ?: 'database',
        getenv('DB_PORT') ?: '5432',
        getenv('DB_DATABASE') ?: 'website'
    ),
    getenv('DB_USERNAME') ?: 'website',
    getenv('DB_PASSWORD') ?: 'website',
    [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]
);

$scalar = static function (PDO $pdo, string $sql, array $args = []) {
    $statement = $pdo->prepare($sql);
    $statement->execute($args);
    return $statement->fetchColumn();
};

$result = ['mode' => $mode];
$fail = static function (string $message) use (&$result): void {
    $result['error'] = $message;
    fwrite(STDERR, $message . "\n");
};

if ($mode === 'business' || $mode === 'persistent') {
    $admin = $pdo->prepare('SELECT role, status, invite_state FROM users WHERE email = ?');
    $admin->execute([$owner]);
    $admin_row = $admin->fetch(PDO::FETCH_ASSOC);
    if (!$admin_row || (int) $admin_row['role'] !== 2 || (int) $admin_row['status'] !== 1
        || (int) $admin_row['invite_state'] !== 1) {
        $fail('owner must be an active, activated administrator');
    }

    $invited = $pdo->prepare('SELECT role, status, invite_state FROM users WHERE email = ?');
    $invited->execute([$member]);
    $member_row = $invited->fetch(PDO::FETCH_ASSOC);
    if (!$member_row || (int) $member_row['role'] !== 1 || (int) $member_row['status'] !== 1
        || (int) $member_row['invite_state'] !== 1) {
        $fail('invited member must be an active, activated ordinary user');
    }

    $mailbox_id = $scalar($pdo, 'SELECT id FROM mailboxes WHERE name = ?', [$marker]);
    if (!$mailbox_id) {
        $fail('mailbox created by the business flow must persist');
    } else {
        $result['mailbox_id'] = (int) $mailbox_id;
        $result['member_has_mailbox'] = (bool) $scalar(
            $pdo,
            'SELECT COUNT(*) FROM mailbox_user WHERE mailbox_id = ? AND user_id = (SELECT id FROM users WHERE email = ?)',
            [$mailbox_id, $member]
        );
        if (!$result['member_has_mailbox']) {
            $fail('the invited member must be attached to the granted mailbox');
        }
        $conversations = (int) $scalar(
            $pdo,
            'SELECT COUNT(*) FROM conversations WHERE mailbox_id = ? AND subject LIKE ?',
            [$mailbox_id, '%' . $marker . '%']
        );
        if ($conversations < 1) {
            $fail('conversation created by the business flow must persist');
        }
        $result['conversations'] = $conversations;
        $result['threads'] = (int) $scalar(
            $pdo,
            'SELECT COUNT(*) FROM threads WHERE conversation_id IN (SELECT id FROM conversations WHERE mailbox_id = ? AND subject LIKE ?)',
            [$mailbox_id, '%' . $marker . '%']
        );
    }
} elseif ($mode === 'fresh') {
    $result['users'] = (int) $scalar($pdo, 'SELECT COUNT(*) FROM users');
    $result['mailboxes'] = (int) $scalar($pdo, 'SELECT COUNT(*) FROM mailboxes');
    $result['conversations'] = (int) $scalar($pdo, 'SELECT COUNT(*) FROM conversations');
    if ($result['users'] !== 1) {
        $fail('a fresh website must contain exactly the declared administrator');
    }
    if ($result['mailboxes'] !== 0 || $result['conversations'] !== 0) {
        $fail('a fresh website must not contain previous business data');
    }
} else {
    $fail('unknown mode: ' . $mode);
}

echo json_encode($result, JSON_UNESCAPED_SLASHES), "\n";
exit(isset($result['error']) ? 1 : 0);
