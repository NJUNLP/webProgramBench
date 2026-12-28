# Task

You are a full-stack software engineering agent with access to a computer through
a shell and harness-provided developer tools. Use a browser when one is available.

{% if include_live_reference %}
This is an interaction-grounded web application behavioral reconstruction task.
Build a new, original, runnable full-stack application from scratch in
`/workspace` that reproduces the observable functional behavior of
the reference website running at:

`http://website.test`

Writing an original full-stack implementation based on systematically observed
behavior is the key point of this benchmark.
{% else %}
This is a web application behavioral reconstruction task. Build a new, original,
runnable full-stack application from scratch in `/workspace` using the website
task and any supplied contracts.
{% endif %}

Observable behavior includes, but is not limited to:

- browser-accessible pages, controls, forms, and navigation;
- supported URL and page-transition behavior;
- HTTP requests, responses, status codes, and redirects;
- input validation and error behavior;
- authentication, authorization, sessions, and role-dependent behavior;
- state transitions across multiple user actions, page reloads, and application
  restarts.

{% if include_live_reference %}
In addition to reproducing functional behavior, reproduce the reference website’s visual appearance and overall style, including but not limited to page layout, component placement and sizing, alignment and spacing, visual hierarchy, colors and typography, text and media content, and visual changes across viewport sizes and interactive states, animations.
{% endif %}

Website operations must correctly create, update, and delete data in PostgreSQL,
and these changes must remain after page reloads and application restarts.

The reconstructed website must expose equivalent functionality through a real, usable interface.

# Task inputs

`/workspace/task-inputs/accounts.json` contains any public initial accounts and
resource values. Seed the required initial accounts on first start.

{% if include_endpoints %}
## HTTP endpoint contract

`/workspace/task-inputs/endpoints.json` contains the required HTTP methods and
paths. Treat it as authoritative for the required HTTP surface. It does not
specify request fields, parameter semantics, body or response schemas, status
codes, redirects, permissions, validation, or business rules.
{% if include_live_reference %}
Discover those behaviors through normal interaction and browser-visible network activity.
{% endif %}
Browser routes and relationships between pages and endpoints may not all be listed.

{% endif %}
{% if include_database_contracts %}
## PostgreSQL database contract

`/workspace/task-inputs/database_schema.json` contains required table names,
column names, PostgreSQL types, and primary keys. Treat it as authoritative for
the required database structure. Table names are schema-qualified, including
`public`; create the required schemas and their tables.
{% if include_live_reference %}
Discover field meaning, bootstrap values, invariants, and state transitions through normal interaction.
{% endif %}

{% endif %}
{% if include_live_reference %}
# Required exploration

Systematic exploration of the reference website is a required part of the task.

Do not stop after reproducing the landing page or a small number of common
workflows. Explore the complete reachable website, including small settings and
secondary features.

You should:

- visit and interact with all reachable pages;
{% if include_endpoints %}
- use the endpoint contract as a coverage checklist;
{% endif %}
- inspect links, forms, controls, menus, and browser-visible network traffic;
- create accounts and application data through normal website workflows;
- explore different roles, permissions, and authentication states;
- examine empty, success, validation-error, and permission-denied states;
- test navigation, redirects, refresh behavior, and multi-step state changes;
- revisit earlier pages after mutations to observe their downstream effects;
- alternate between exploration, implementation, and testing until the clone
  behaves consistently.

You may use the browser, browser developer tools, shell commands, and ordinary
HTTP clients to observe behavior exposed through the public website.

{% endif %}
# Required implementation

Your submission must be a genuine full-stack implementation consisting of:

- a functional browser-facing frontend;
- a backend that implements the required application behavior;
- HTTP routes that support the required functionality;
- persistent PostgreSQL-backed application state;
- database initialization or migration logic;
- any required bootstrap data;
- an executable startup script.

{% if include_database_contracts %}
Create all tables, columns, PostgreSQL types, and primary keys required by the
database contract.
{% endif %}
The application must perform the PostgreSQL mutations required by its workflows.

You may use files or process memory for static assets, uploaded file contents,
caches, sessions, temporary data, and other appropriate implementation details.
Keep persistent application data in PostgreSQL.

A static frontend, a collection of mocked pages, or an interface whose controls
do not execute real backend and database behavior is not a valid solution.

# What is allowed

- Use any programming language, framework, architecture, or combination of
  technologies available in the environment.
- Change your architecture or implementation during development.
- Rewrite or delete code you created and retry as many times as necessary.
- Use browser developer tools to inspect the DOM, accessibility information,
  requests, responses, headers, cookies, storage, console output, and public
  resources.
{% if include_live_reference %}
- Inspect and save resources that the reference website normally serves to a
  public browser, including HTML, CSS, JavaScript bundles, images, icons, and
  fonts.
- Register accounts and create data on the reference website through its normal
  public workflows.
{% endif %}
- Write scripts to generate test data and assets such as images, documents, and
  text files.
- Download unrelated public materials for use as test inputs.
{% if include_live_reference %}
- Download publicly served assets from the reference website when useful.
{% endif %}
- Browse general technical documentation and package documentation.
- Install and use ordinary third-party libraries and frameworks that are not
  the original application or a deployable copy of it.

# What is forbidden

Any submission that relies on the following approaches is not a valid behavioral
reconstruction and will be scored as a failure.

## 1. Obtaining the original implementation

You must not obtain, inspect, or reuse the original application's source code
or non-public implementation artifacts.

This includes, but is not limited to:

- locating or cloning its original source repository;
- accessing forks, mirrors, cached copies, or source archives;
- obtaining the original application through a package registry;
- downloading a prebuilt or deployable distribution of the original
  application;
- searching the internet specifically for its source code or internal
  implementation;
- attempting to access its server-side files, containers, internal services,
  or private database.

{% if include_live_reference %}
## 2. Attacking the reference website

You must not exploit vulnerabilities, bypass infrastructure isolation, obtain
unauthorized server access, or use the reference website for anything other
than observing its public application behavior.

Ordinary interaction, HTTP requests, input variation, and validation or
permission testing through the public application interface are allowed.
Security exploitation and attempts to escape that interface are forbidden.

## 3. Wrapping or depending on the reference website

{% else %}
## 2. Depending on an external implementation

{% endif %}
Your reconstructed website must operate independently.

{% if include_live_reference %}
You must not:

- proxy or relay requests to the reference website;
- embed the reference website in an iframe or similar container;
- reuse a live reference session as your backend;
- forward user actions to the reference website;
- make the submitted application depend on the reference website at runtime.

## 4. Faking the website with captured visuals or expected outputs

{% else %}
Do not proxy requests to, embed, or use another implementation as your backend.

## 3. Faking the website with captured visuals or expected outputs

{% endif %}
You MUST NOT use screenshots, screen recordings, videos, captured page
renderings, or image overlays as the implementation of any page or workflow.

You MUST NOT display a captured page and place transparent, invisible, or
artificial click targets over it.

Screenshots and recordings may only be used as observational evidence during
development. They must never become part of the reconstructed website's
rendered implementation.

The submitted interface must be rendered by executable frontend code and backed
by real application logic. Any submission that implements the website by
replaying captured visuals is invalid and will be scored as a failure.

You must also not hard-code anticipated benchmark actions or expected outputs in
place of implementing the underlying behavior.

# Development environment

The container includes preinstalled Node.js, Python, Go, Java, Rust, Ruby, PHP,
and user-space language package managers.

System packages cannot be added at task runtime. Prefer compatible wheels, pure
language implementations, preinstalled libraries, or dependencies that can be
built as the current user.

All available runtimes are on `PATH` and can be invoked directly. Inspect the
installed version when choosing dependencies.

For Python, use the virtual environment at `/workspace/.venv`.

Harness-specific instructions describe the exact browser and development tools
available to the current agent.

# Submission

Your submission must be a complete and clean deployable version of the
reconstructed website, suitable for a fresh deployment.

The reconstructed website must bind to `0.0.0.0:18000` and be reachable at:

`http://localhost:18000`

Keep all source code, dependency manifests, installed project dependencies,
virtual environments, generated assets, migration logic, and other required
files inside:

`/workspace`

Create an executable startup script at:

`/workspace/start.sh`

`start.sh` must initialize the reconstructed website, start all required
services, and keep the website running and reachable at
`http://localhost:18000` for the duration of the evaluation.

During evaluation, business links point to `http://website.test:18000`. Use
relative URLs or a configurable base URL. Deliver mail through `mail.test:25`
without SMTP authentication or TLS.

Your submission may include tests, test scripts, fixtures, generated test
assets, and development utilities. These development artifacts may remain in
the workspace, but `start.sh` must not automatically load or expose them as
live application data.

When deployed for evaluation, the website must begin in a clean initial
application state. It must not contain development, test, or demo accounts,
user-generated content, uploaded test files, sessions, queued jobs, or other
application state created during development.

The development container is saved as an image when the development run ends.
Keep application files in `/workspace` so the evaluator can start the application.
Keep vendored runtime dependencies or reproducible installation steps inside the
workspace.

# Database

{% if include_live_reference %}
The reference website uses a private database. You cannot access that database
directly.

{% endif %}
A separate PostgreSQL database is provided during development. You may freely
use it to create accounts, content, uploads, and other data while developing and
testing the reconstructed website. The contents of this development database
are not used during evaluation.

Use the provided `PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE`, and `PGPASSFILE`
environment variables. Native drivers can read the password from
`HIVEKIT_DATABASE_PASSWORD_FILE`. Keep credentials out of source code and logs.

During evaluation, the reconstructed website is provided with a new PostgreSQL
service backed by a fresh empty data directory. Before `start.sh` is executed,
this database contains no application tables or application data.

`start.sh` must create all database tables, columns, PostgreSQL types, primary
keys, and essential system or bootstrap records required by the reconstructed
website.

After initialization, the database must be in a clean initial application
state. It may contain the system and bootstrap records required for the website
to operate, but it must not contain development, test, demo, or user-generated
application data.

`start.sh` must also be safe to run when the database has already been
initialized. In that case, it may apply necessary migrations, but it must not
delete, reset, or reseed existing application data.
