#!/usr/bin/env php
<?php

declare(strict_types=1);

// Create only the resources declared by the shared initial resource values.
// Every write goes through the application's own models, password mutator,
// Hashids connection and company setup routine; no raw SQL inserts.
//
// Re-running is safe: existing accounts, companies and business settings are
// left untouched. Membership, the declared company-scoped role, the
// installation marker and the completed profile flag are ensured again so an
// interrupted first boot can finish.

use Crater\Models\Address;
use Crater\Models\Company;
use Crater\Models\CompanySetting;
use Crater\Models\Country;
use Crater\Models\Currency;
use Crater\Models\FileDisk;
use Crater\Models\Setting;
use Crater\Models\User;
use Database\Seeders\CountriesTableSeeder;
use Database\Seeders\CurrenciesTableSeeder;
use Illuminate\Support\Facades\Storage;
use Silber\Bouncer\BouncerFacade;
use Vinkla\Hashids\Facades\Hashids;

require '/var/www/vendor/autoload.php';

$app = require '/var/www/bootstrap/app.php';
$kernel = $app->make(Illuminate\Contracts\Console\Kernel::class);
$kernel->bootstrap();

$values = json_decode(
    file_get_contents('/opt/wcs/input/provided_resource_values.json'),
    true,
    512,
    JSON_THROW_ON_ERROR
)['resources']['Initial administrator account'];

$email = $values['INITIAL_ADMIN_EMAIL'];
$password = $values['INITIAL_ADMIN_PASSWORD'];

// Reference data the upstream application normally seeds from its web
// installer. Only populate empty tables; never delete or rewrite existing rows.
if (Currency::count() === 0) {
    (new CurrenciesTableSeeder())->run();
    echo "currencies seeded\n";
}

if (Country::count() === 0) {
    (new CountriesTableSeeder())->run();
    echo "countries seeded\n";
}

$usd = Currency::where('code', 'USD')->first();

if (! $usd) {
    throw new RuntimeException('USD currency reference data is missing');
}

if (! Country::whereKey(1)->exists()) {
    throw new RuntimeException('country reference data is missing');
}

$userCreated = false;
$user = User::where('email', $email)->first();

if (! $user) {
    $user = new User();
    $user->name = 'Admin';
    $user->email = $email;
    $user->password = $password; // Hashed by User::setPasswordAttribute.
    $user->role = 'super admin';
    $user->save();
    $userCreated = true;
    echo "administrator account created\n";
} else {
    echo "administrator account already exists\n";
}

$companyCreated = false;
$company = Company::where('slug', 'crater')->first();

if (! $company) {
    $company = Company::create([
        'name' => 'Crater',
        'owner_id' => $user->id,
        'slug' => 'crater',
    ]);

    $company->unique_hash = Hashids::connection(Company::class)->encode($company->id);
    $company->save();

    // Native company setup: company-scoped super admin role with the configured
    // abilities, four payment methods, eleven units and default settings.
    $company->setupDefaultData();
    $companyCreated = true;
    echo "company workspace created\n";
} else {
    echo "company workspace already exists\n";
}

// Membership and the declared company-scoped role are ensured on every start;
// both operations are non-destructive and let a partially completed first boot
// recover without overwriting account, company or business settings.
$user->companies()->syncWithoutDetaching([$company->id]);
BouncerFacade::scope()->to($company->id);
$user->assign('super admin');

if ($companyCreated) {
    // Override the upstream defaults that are unsuitable for this experiment:
    // USD is currency id 1, the UI runs in UTC/en, and PDFs must be stored on
    // the private local disk before any document is created.
    CompanySetting::setSettings([
        'currency' => $usd->id,
        'time_zone' => 'UTC',
        'language' => 'en',
        'save_pdf_to_disk' => 'YES',
        'notification_email' => 'noreply@mail.test',
    ], $company->id);

    Address::create([
        'company_id' => $company->id,
        'country_id' => 1,
    ]);
}

if ($userCreated) {
    $user->setSettings(['language' => 'en']);
}

// The installation gate requires the storage marker and profile_complete:
// writing only one of them leaves the SPA redirecting forever.
Setting::setSetting('profile_complete', 'COMPLETED');
Storage::disk('local')->put('database_created', 'database_created');

$fileDisk = FileDisk::whereSetAsDefault(true)->first();

if ($fileDisk) {
    echo "initialization complete (default disk: {$fileDisk->name})\n";
} else {
    echo "initialization complete (warning: no default file disk)\n";
}
