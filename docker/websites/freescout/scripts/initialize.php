#!/usr/bin/env php
<?php

declare(strict_types=1);

// Idempotent startup initialization: create only the administrator declared in
// the shared initial resource values and seed the native system settings the
// experiment needs. Existing accounts and options are never overwritten.

require '/var/www/html/vendor/autoload.php';

$app = require '/var/www/html/bootstrap/app.php';
$kernel = $app->make(Illuminate\Contracts\Console\Kernel::class);
$kernel->bootstrap();

$values = json_decode(
    file_get_contents('/opt/wcs/input/provided_resource_values.json'),
    true,
    512,
    JSON_THROW_ON_ERROR
)['resources']['Bootstrap administrator account'];

$email = $values['BOOTSTRAP_ADMIN_EMAIL'];
$password = $values['BOOTSTRAP_ADMIN_PASSWORD'];

// The upstream installer creates the administrator only when no admin exists,
// so a renamed or edited administrator is never duplicated on restart.
if (!\App\User::where('role', \App\User::ROLE_ADMIN)->exists()) {
    $user = new \App\User();
    $user->first_name = 'Admin';
    $user->last_name = 'Owner';
    $user->email = $email;
    $user->password = \Illuminate\Support\Facades\Hash::make($password);
    $user->role = \App\User::ROLE_ADMIN;
    $user->status = \App\User::STATUS_ACTIVE;
    $user->invite_state = \App\User::INVITE_STATE_ACTIVATED;
    $user->timezone = 'UTC';
    $user->save();
    echo "administrator created: {$email}\n";
} else {
    echo "administrator already exists: {$email}\n";
}

// System mail settings read by App\Misc\Mail::setSystemMailDriver(). They point
// at the experiment SMTP relay: plain SMTP, no authentication, no TLS.
$options = [
    'company_name' => 'FreeScout',
    'mail_driver' => 'smtp',
    'mail_host' => 'mail.test',
    'mail_port' => '25',
    'mail_username' => '',
    'mail_password' => '',
    'mail_encryption' => '',
    'mail_from' => 'noreply@mail.test',
];

foreach ($options as $name => $value) {
    if (!\App\Option::where('name', $name)->exists()) {
        \App\Option::set($name, $value);
        echo "option seeded: {$name}\n";
    }
}

// Marks the Web installer as completed. canInstall then applies the configured
// installedAlreadyAction (config/installer.php), which redirects to the
// dashboard instead of showing the installer; it is not a 404.
$installed_marker = storage_path('.installed');
if (!file_exists($installed_marker)) {
    touch($installed_marker);
}
