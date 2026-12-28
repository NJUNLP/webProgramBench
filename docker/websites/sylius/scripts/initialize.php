<?php

declare(strict_types=1);

/**
 * Idempotent Sylius baseline initialiser.
 *
 * It reads the administrator values from provided_resource_values.json and
 * creates the starting store with Sylius' native Doctrine models (no raw SQL
 * inserts). Every object is looked up by its natural key first, so re-running
 * the script on an existing database keeps the current business state. New
 * objects are persisted in a single flush, which Doctrine wraps in one
 * transaction: an interrupted first start therefore leaves no half-seeded
 * store behind.
 */

use Doctrine\ORM\EntityManagerInterface;
use Sylius\Bundle\PayumBundle\Model\GatewayConfig as PayumGatewayConfig;
use Sylius\Component\Addressing\Model\Country;
use Sylius\Component\Addressing\Model\Scope;
use Sylius\Component\Addressing\Model\Zone;
use Sylius\Component\Addressing\Model\ZoneInterface;
use Sylius\Component\Addressing\Model\ZoneMember;
use Sylius\Component\Core\Model\AdminUser;
use Sylius\Component\Core\Model\AdminUserInterface;
use Sylius\Component\Core\Model\Channel;
use Sylius\Component\Core\Model\PaymentMethod;
use Sylius\Component\Core\Model\ShippingMethod;
use Sylius\Component\Core\Model\Taxon;
use Sylius\Component\Currency\Model\Currency;
use Sylius\Component\Locale\Model\Locale;
use Sylius\Component\Shipping\Calculator\DefaultCalculators;
use Sylius\Component\Shipping\Model\ShippingMethodInterface;
use Sylius\Component\Taxation\Model\TaxCategory;

require '/app/vendor/autoload.php';

const WCS_LOCALE = 'en_US';
const WCS_CURRENCY = 'USD';
const WCS_COUNTRY = 'US';
const WCS_ZONE = 'US';
const WCS_TAX_CATEGORY = 'standard';
const WCS_TAXON = 'category';
const WCS_CHANNEL = 'WCS_WEB';
const WCS_HOSTNAME = 'website.test';
const WCS_PAYMENT_METHOD = 'wcs_cash_on_delivery';
const WCS_SHIPPING_METHOD = 'wcs_flat_rate';

/**
 * @param array<string, mixed> $criteria
 */
function wcsFindOne(EntityManagerInterface $entityManager, string $class, array $criteria): ?object
{
    return $entityManager->getRepository($class)->findOneBy($criteria);
}

/**
 * @return array<string, string>
 */
function wcsReadAdminValues(): array
{
    $path = getenv('WCS_INITIAL_VALUES') ?: '/opt/wcs/input/provided_resource_values.json';
    if (!is_file($path)) {
        throw new RuntimeException(sprintf('Initial values file "%s" does not exist.', $path));
    }

    /** @var array<string, mixed> $document */
    $document = json_decode((string) file_get_contents($path), true, 512, JSON_THROW_ON_ERROR);
    $resource = $document['resources']['InitialAdministratorAccount'] ?? null;
    if (!is_array($resource)) {
        throw new RuntimeException('provided_resource_values.json has no InitialAdministratorAccount resource.');
    }

    $values = [];
    foreach (['INITIAL_ADMIN_EMAIL', 'INITIAL_ADMIN_USERNAME', 'INITIAL_ADMIN_PASSWORD'] as $name) {
        $value = $resource[$name] ?? null;
        if (!is_string($value) || $value === '') {
            throw new RuntimeException(sprintf('Initial value "%s" is missing.', $name));
        }
        $values[$name] = $value;
    }

    return $values;
}

function wcsBootEntityManager(): EntityManagerInterface
{
    if (!class_exists(\App\Kernel::class)) {
        throw new RuntimeException(
            'App\\Kernel is not autoloadable. The source adaptation must register App\\ in composer.json autoload and keep symfony/runtime in require.',
        );
    }

    $kernel = new \App\Kernel('prod', false);
    $kernel->boot();
    $container = $kernel->getContainer();

    foreach (['doctrine', 'doctrine.orm.entity_manager'] as $id) {
        try {
            $service = $container->get($id);
        } catch (Throwable) {
            continue;
        }

        if ($service instanceof EntityManagerInterface) {
            return $service;
        }

        if (is_object($service) && method_exists($service, 'getManager')) {
            $manager = $service->getManager();
            if ($manager instanceof EntityManagerInterface) {
                return $manager;
            }
        }
    }

    throw new RuntimeException('Could not obtain the Doctrine entity manager from the Sylius container.');
}

try {
    $adminValues = wcsReadAdminValues();
    $entityManager = wcsBootEntityManager();

    $locale = wcsFindOne($entityManager, Locale::class, ['code' => WCS_LOCALE]);
    if (null === $locale) {
        $locale = new Locale();
        $locale->setCode(WCS_LOCALE);
        $entityManager->persist($locale);
    }

    $currency = wcsFindOne($entityManager, Currency::class, ['code' => WCS_CURRENCY]);
    if (null === $currency) {
        $currency = new Currency();
        $currency->setCode(WCS_CURRENCY);
        $entityManager->persist($currency);
    }

    $country = wcsFindOne($entityManager, Country::class, ['code' => WCS_COUNTRY]);
    if (null === $country) {
        $country = new Country();
        $country->setCode(WCS_COUNTRY);
        $country->setEnabled(true);
        $entityManager->persist($country);
    }

    $zone = wcsFindOne($entityManager, Zone::class, ['code' => WCS_ZONE]);
    if (null === $zone) {
        $zone = new Zone();
        $zone->setCode(WCS_ZONE);
        $zone->setName('United States');
        $zone->setType(ZoneInterface::TYPE_COUNTRY);
        $zone->setScope(Scope::ALL);

        $zoneMember = new ZoneMember();
        $zoneMember->setCode(WCS_COUNTRY);
        $zone->addMember($zoneMember);

        $entityManager->persist($zone);
    }

    $taxCategory = wcsFindOne($entityManager, TaxCategory::class, ['code' => WCS_TAX_CATEGORY]);
    if (null === $taxCategory) {
        $taxCategory = new TaxCategory();
        $taxCategory->setCode(WCS_TAX_CATEGORY);
        $taxCategory->setName('Standard');
        $taxCategory->setDescription('Default tax category for the seeded catalogue.');
        $entityManager->persist($taxCategory);
    }

    $taxon = wcsFindOne($entityManager, Taxon::class, ['code' => WCS_TAXON]);
    if (null === $taxon) {
        $taxon = new Taxon();
        $taxon->setCode(WCS_TAXON);
        $taxon->setEnabled(true);
        $taxon->setCurrentLocale(WCS_LOCALE);
        $taxon->setFallbackLocale(WCS_LOCALE);
        $taxon->setName('Category');
        $taxon->setSlug('category');
        $entityManager->persist($taxon);
    }

    $channel = wcsFindOne($entityManager, Channel::class, ['code' => WCS_CHANNEL]);
    if (null === $channel) {
        $channel = new Channel();
        $channel->setCode(WCS_CHANNEL);
        $channel->setName('WCS Web');
        $channel->setHostname(WCS_HOSTNAME);
        $channel->setEnabled(true);
        $channel->setTaxCalculationStrategy('order_items_based');
        $channel->setBaseCurrency($currency);
        $channel->setDefaultLocale($locale);
        $channel->addCurrency($currency);
        $channel->addLocale($locale);
        $channel->setDefaultTaxZone($zone);
        $channel->setMenuTaxon($taxon);
        $channel->setContactEmail($adminValues['INITIAL_ADMIN_EMAIL']);
        $channel->setAccountVerificationRequired(true);
        $channel->addCountry($country);
        $entityManager->persist($channel);
    }

    $paymentMethod = wcsFindOne($entityManager, PaymentMethod::class, ['code' => WCS_PAYMENT_METHOD]);
    if (null === $paymentMethod) {
        $gatewayConfig = new PayumGatewayConfig();
        $gatewayConfig->setFactoryName('offline');
        $gatewayConfig->setGatewayName('Offline');
        $gatewayConfig->setConfig([]);
        $gatewayConfig->setUsePayum(true);

        $paymentMethod = new PaymentMethod();
        $paymentMethod->setCode(WCS_PAYMENT_METHOD);
        $paymentMethod->setEnabled(true);
        $paymentMethod->setGatewayConfig($gatewayConfig);
        $paymentMethod->setCurrentLocale(WCS_LOCALE);
        $paymentMethod->setFallbackLocale(WCS_LOCALE);
        $paymentMethod->setName('Cash on delivery');
        $paymentMethod->setDescription('Pay when the order is delivered.');
        $paymentMethod->addChannel($channel);
        $entityManager->persist($paymentMethod);
    }

    $shippingMethod = wcsFindOne($entityManager, ShippingMethod::class, ['code' => WCS_SHIPPING_METHOD]);
    if (null === $shippingMethod) {
        $shippingMethod = new ShippingMethod();
        $shippingMethod->setCode(WCS_SHIPPING_METHOD);
        $shippingMethod->setEnabled(true);
        $shippingMethod->setZone($zone);
        $shippingMethod->setCalculator(DefaultCalculators::FLAT_RATE);
        $shippingMethod->setConfiguration([WCS_CHANNEL => ['amount' => 500]]);
        $shippingMethod->setTaxCategory($taxCategory);
        $shippingMethod->setCategoryRequirement(ShippingMethodInterface::CATEGORY_REQUIREMENT_MATCH_NONE);
        $shippingMethod->setCurrentLocale(WCS_LOCALE);
        $shippingMethod->setFallbackLocale(WCS_LOCALE);
        $shippingMethod->setName('Flat rate');
        $shippingMethod->setDescription('Flat shipping rate for the United States zone.');
        $shippingMethod->addChannel($channel);
        $entityManager->persist($shippingMethod);
    }

    $admin = wcsFindOne($entityManager, AdminUser::class, ['email' => $adminValues['INITIAL_ADMIN_EMAIL']]);
    if (null === $admin) {
        $admin = new AdminUser();
        $admin->setEmail($adminValues['INITIAL_ADMIN_EMAIL']);
        $admin->setEmailCanonical(mb_strtolower($adminValues['INITIAL_ADMIN_EMAIL']));
        $admin->setUsername($adminValues['INITIAL_ADMIN_USERNAME']);
        $admin->setUsernameCanonical(mb_strtolower($adminValues['INITIAL_ADMIN_USERNAME']));
        $admin->setPlainPassword($adminValues['INITIAL_ADMIN_PASSWORD']);
        $admin->setEnabled(true);
        $admin->addRole(AdminUserInterface::DEFAULT_ADMIN_ROLE);
        $admin->addRole(AdminUserInterface::API_ACCESS_ROLE);
        $admin->setLocaleCode(WCS_LOCALE);
        $entityManager->persist($admin);
    }

    // One flush = one Doctrine transaction, so an interrupted first start
    // does not leave a partially linked store behind.
    $entityManager->flush();

    fwrite(STDOUT, "Sylius baseline initialisation completed (channel " . WCS_CHANNEL . ").\n");
    exit(0);
} catch (Throwable $exception) {
    fwrite(STDERR, sprintf("Sylius baseline initialisation failed: %s\n", $exception->getMessage()));
    exit(1);
}
