/**
 * Idempotent initial-state setup for the TaskView website adapter.
 *
 * Runs inside the api service after the one-shot migration container has
 * completed successfully and before pm2 starts the production server:
 *
 *   database healthy -> migration exit 0 -> initialize.ts -> pm2-runtime
 *
 * The database migration seeds exactly one account (tv_auth.users row with
 * email test@mail.dest, created by
 * api/src/migrations/taskview/sql/0.0.0/app/auth/app_permissions.sql) and later
 * migrations give it a personal organization, an `owner` organization_members
 * row and an Inbox goal. That account cannot receive mail because it is outside
 * the experiment mail domain, so this script claims it for the declared initial
 * resource using the application's own model layer:
 *
 *   AuthModel.getUserByLogin(email, true)  -> native lookup
 *   AuthModel.updateUserCredentials(...)   -> native transactional update of
 *                                             users, organization_members,
 *                                             collaboration.users and
 *                                             sso_identities
 *
 * It never issues SQL that writes business tables and never overwrites existing
 * business state: if an account with the target email already exists the script
 * logs and exits 0. If neither the target account nor the migration seed exists,
 * a read-only guard distinguishes an un-migrated database (empty tv_auth.users,
 * non-zero exit so the api service does not start) from an account the operator
 * renamed (accounts exist, leave them untouched).
 */
import { readFileSync } from 'node:fs';

import { hashSync } from 'bcryptjs';

import { Database } from '../src/modules/db';
import AuthModel from '../src/tv-modules/auth/AuthModel';

const DEFAULTS = {
    inputPath: process.env.WCS_PROVIDED_VALUES ?? '/opt/wcs/input/provided_resource_values.json',
    // Seeded by migration 0.0.0 (app_permissions.sql) on self-hosted installs.
    seedEmail: 'test@mail.dest',
} as const;

const RESOURCE = 'InitialUserAccount';

type ProvidedValues = {
    resources?: Record<string, Record<string, string | undefined>>;
};

function readProvidedValues(path: string): Record<string, string | undefined> {
    let raw: string;
    try {
        raw = readFileSync(path, 'utf8');
    } catch (error) {
        throw new Error(`cannot read provided resource values at ${path}: ${(error as Error).message}`);
    }
    if (raw.trim() === '') {
        throw new Error(`${path} is empty; this adapter declares the ${RESOURCE} initial resource`);
    }
    const document = JSON.parse(raw) as ProvidedValues;
    const values = document.resources?.[RESOURCE];
    if (!values) {
        throw new Error(`${path} does not declare resources.${RESOURCE}`);
    }
    for (const name of ['INITIAL_USER_LOGIN', 'INITIAL_USER_EMAIL', 'INITIAL_USER_PASSWORD']) {
        if (!values[name]) {
            throw new Error(`${path} is missing resources.${RESOURCE}.${name}`);
        }
    }
    return values;
}

async function main(): Promise<void> {
    const values = readProvidedValues(DEFAULTS.inputPath);
    const login = values.INITIAL_USER_LOGIN as string;
    const email = values.INITIAL_USER_EMAIL as string;
    const password = values.INITIAL_USER_PASSWORD as string;

    const model = new AuthModel();

    // Idempotence: the declared account already exists, keep its state untouched.
    const existing = await model.getUserByLogin(email, true);
    if (existing) {
        console.log(
            `[initialize] ${RESOURCE} already present (id=${existing.id}, email=${existing.email}); nothing to do`
        );
        return;
    }

    const seed = await model.getUserByLogin(DEFAULTS.seedEmail, true);
    if (!seed) {
        // Read-only diagnostic: distinguishes "the account was renamed by the
        // operator" from "the database was never migrated". It never writes.
        let existingUsers: number;
        try {
            const result = await Database.getInstance().query(
                'select count(*)::int as count from tv_auth.users'
            );
            existingUsers = Number((result.rows[0] as { count?: number } | undefined)?.count ?? 0);
        } catch (error) {
            throw new Error(
                `cannot read tv_auth.users, the database is not in the expected migrated state: ${(error as Error).message}`
            );
        }

        if (existingUsers > 0) {
            console.warn(
                `[initialize] neither ${email} nor the migration seed account exists, but ${existingUsers} account(s) do; ` +
                    'leaving the existing state untouched'
            );
            return;
        }

        throw new Error(
            `no accounts exist and the migration seed account ${DEFAULTS.seedEmail} is missing; ` +
                'the database is not in the expected migrated state'
        );
    }

    const result = await model.updateUserCredentials({
        userId: seed.id,
        oldEmail: seed.email,
        login,
        email,
        passwordHash: hashSync(password, 10),
    });

    if (result !== 'ok') {
        throw new Error(`AuthModel.updateUserCredentials returned "${result}" for user ${seed.id}`);
    }

    console.log(
        `[initialize] claimed migration seed account ${DEFAULTS.seedEmail} as ${email} (login=${login}); ` +
            'personal organization, owner membership and Inbox preserved'
    );
}

main().then(
    () => process.exit(0),
    (error: unknown) => {
        console.error(`[initialize] failed: ${(error as Error).message}`);
        process.exit(1);
    }
);
