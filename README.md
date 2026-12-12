# Accounts

> https://api.innohassle.ru/accounts/v0

[![GitHub Actions pre-commit](https://img.shields.io/github/actions/workflow/status/one-zero-eight/InNoHassle-Accounts/pre-commit.yaml?label=pre-commit)](https://github.com/one-zero-eight/InNoHassle-Accounts/actions)

[![Lines of Code](https://sonarcloud.io/api/project_badges/measure?project=one-zero-eight_InNoHassle-Accounts&metric=ncloc)](https://sonarcloud.io/summary/new_code?id=one-zero-eight_InNoHassle-Accounts)
[![Bugs](https://sonarcloud.io/api/project_badges/measure?project=one-zero-eight_InNoHassle-Accounts&metric=bugs)](https://sonarcloud.io/summary/new_code?id=one-zero-eight_InNoHassle-Accounts)
[![Vulnerabilities](https://sonarcloud.io/api/project_badges/measure?project=one-zero-eight_InNoHassle-Accounts&metric=vulnerabilities)](https://sonarcloud.io/summary/new_code?id=one-zero-eight_InNoHassle-Accounts)

## Table of contents

Did you know that GitHub supports table of
contents [by default](https://github.blog/changelog/2021-04-13-table-of-contents-support-in-markdown-files/) 🤔

## About

This is the API for accounts service in InNoHassle ecosystem.

### Features

- 🧑‍🔧 User Management
    - 🔑 Authenticate with Innopolis SSO
    - 📱 Connect Telegram account
    - ℹ️ Get user info
- 🛡️ [Authentication and gateway](#authentication)

### Technologies

- [Python 3.13](https://www.python.org/downloads/) & [uv](https://docs.astral.sh/uv/)
- [FastAPI](https://fastapi.tiangolo.com/) & [Pydantic](https://docs.pydantic.dev/latest/)
- Database and ORM: [MongoDB](https://www.mongodb.com/), [Beanie](https://beanie-odm.dev/)
- Formatting and linting: [Ruff](https://docs.astral.sh/ruff/), [prek](https://prek.j178.dev/)
- Deployment: [Docker](https://www.docker.com/), [Docker Compose](https://docs.docker.com/compose/),
  [GitHub Actions](https://github.com/features/actions)

## Authentication

Angie asks Accounts to exchange the browser session or API key for an Ed25519 JWT addressed to one service.
The signed payload includes `typ` (`user`, `service` or `tv`). Production and development use different keys and issuers.
Accounts exchanges legacy RS256 credentials during migration. Receivers never accept them directly.

The [standalone SDK](inh_accounts_sdk.py) requires `httpx`, `joserfc`, `pydantic` and `cachetools`.
Invalid tokens return `None`. Map `VerificationKeysUnavailableError` to HTTP 503 rather than asking users to sign in again.
See [Monorepo’s guide](https://github.com/one-zero-eight/monorepo/blob/main/AUTH.md) for service integration and local signing.

| Credential | Purpose and lifetime |
| --- | --- |
| Signed session cookie | Browser identity; sliding fourteen-day lifetime, not revocable server-side |
| `inh_svc_` API key | One per production process; `auto` (14 August rotation) or `in-3-month` expiry |
| `inh_svc_dev_` API key | Access to your own data; chosen expiry up to 30 days; no roles in its JWT |
| `inh_tv_` API key | Room TV credential from the device flow; ten-year expiry, Room Booking only |
| Internal JWT | Angie → one receiver; five minutes, never accepted as an external gateway credential |
| Development internal JWT | One-day credential for local services, not accepted in production |
| Mirror transfer code | Hashed, atomic, single-use code; expires after one minute |

API keys contain 43 random base62 characters followed by six base62 CRC32 characters. The checksum rejects
scanner noise; authentication uses SHA-256 hashes stored in MongoDB. Keys are shown once. Leak-scanner pattern:
`inh_(svc_dev|svc|tv)_[0-9A-Za-z]{49}`. Stored scopes can change without reissuing a key; revocation/scope changes
may take 30 seconds to reach the gateway cache. Already issued internal JWTs remain valid until expiry.

### Identity, roles and scopes

- **User:** identity is `uid` (with matching `sub`), plus email, name, Telegram identity and roles
  (`innohassle_admin`, `staff`, `student`). User-only endpoints reject service credentials.
- **S2S:** service `sub` is an audit label, not a user ID or permission. `scope` contains only grants for the
  requested audience. `act_sub=all` means no user; the receiving operation must explicitly accept this grant.
- **On-behalf:** explicitly enabled `bot`, `ai-tools` and `room-booking/book-for-user` operations use the signed `act_sub` user and their rights.
  The client selects an actor at the gateway with `X-Innohassle-User-Id`, or `X-Telegram-User-Id` for bot profiles.
  Sending both headers, duplicates or invalid values is forbidden. Receivers never trust these headers for
  internal JWTs; local/development internal credentials must omit them.
- **Developer key:** any registered scopes may be requested, including S2S, but `act_sub` is always the owner.
  Roles are omitted even for an administrator's key. It cannot impersonate another owner or obtain unrestricted
  S2S access. Only operations declaring `act_sub="uid"` accept it and must enforce ownership/filter results.

Profiles are independent: `bot` does not grant `s2s` or `ai-tools`. The closed registry in
[`ApiScope`](src/modules/api_keys/schemas.py)
also contains action grants: `accounts/read-users`, `accounts/export-users`, `accounts/issue-sport-token` and
`schedule/import-schedule`. Unknown or suffixed scopes are rejected; there are no new `:me` scope variants.
Accounts reads/export/sport issuance enforce the same owner binding. Explicit bearer credentials cannot inherit
privileges from an administrator cookie.

## Issuing and revoking API keys

Use Accounts Swagger with your signed-in session:

- Administrator: `POST /api-keys`, `GET /api-keys`, `POST /api-keys/{id}/revoke`.
- Any user, for their own developer keys: `POST /api-keys/me`, `GET /api-keys/me`,
  `POST /api-keys/me/{id}/revoke`. The owner comes only from the session, not request data.
- Room TV: approve the existing device flow to issue its opaque key; approval requires an administrator.

Issue one least-privilege production key per process, not a shared Monorepo credential. From the **Monorepo root**,
`uv run scripts/prepare.py` prints the required outgoing scopes per configured process without issuing keys.
Self-profile/admin decisions use signed claims; retain `accounts/read-users` only for actual other-user lookups.

## Local Accounts

Run commands from the **Accounts root**, following its general installation instructions. In development,
Ed25519 and legacy RSA keys are generated on first startup and persisted in MongoDB; OpenSSL setup is unnecessary.
The local session cookie is `inh-session`, without Secure, for HTTP localhost.

1. Issue your own production `inh_svc_dev_` key with `accounts/read-users`.
2. Configure `prod_accounts: {api_url: https://api.innohassle.ru/accounts/v0, api_key: ...}` in local Accounts settings.
3. Call `POST /innohassle-local-dev/login?user_id=<your UID>` to copy only your own profile into the local database.
   No arbitrary-user impersonation or copied production administrator privilege is offered.
4. Run `uv run -m scripts.make_admin <uid>` for local administration; it refuses production.

Point local receivers' `accounts.api_url` at this Accounts instance; they fetch its dev JWKS instead of official
committed keys. Exercise `GET /internal/token?aud=clubs` directly with the local cookie or a local service key;
the JWT comes back in `X-Internal-Authorization`. Local service keys require a local gateway for
service-to-service calls; they cannot use `/dev/internal-token`. Accounts Swagger uses the local session automatically.

## Gateway operation

Accounts owns `gateway/angie.conf`, shared `gateway/locations.conf`, `gateway/snippets/inh-auth.conf`,
`gateway/monorepo.compose.yaml`, standalone `docker-compose.gateway.yaml` and `tests/gateway/`.
Monorepo owns only the receiving services, SDK, callers and consumer-side gateway HTTP mocks.

From the **Accounts root**, with Docker Compose >= 5.3.0:

```bash
MONOREPO_DIR=../monorepo docker compose -f docker-compose.gateway.yaml --profile gateway config --quiet
MONOREPO_DIR=../monorepo docker compose -f docker-compose.gateway.yaml --profile gateway up --build
```

Do **not** merge this standalone file with Accounts' local-only `docker-compose.yaml`. `MONOREPO_DIR` selects the
sibling checkout (e.g. `../monorepo-s2s`); Compose include preserves its build contexts, settings mounts and database
resources while removing API host ports. Accounts builds from its own checkout; `ACCOUNTS_SETTINGS_PATH` optionally
selects its settings file. The combined stack uses the included Mongo host `mongodb`, not the original Accounts-only
Compose host `db`. Configure `mongo.uri` deliberately; the original Compose file/volume remains unchanged.

For an existing combined stack, retain its Compose project name with `-p` to preserve network/volume identities.
Do not start a second project or silently switch an existing database URI; this configuration does not migrate,
rename or delete existing data. The local public listener binds loopback :8088; :8080 stays Docker-internal.
Only the trusted TLS edge should reach the public listener and set `X-Forwarded-Proto`; Angie preserves http/https
and otherwise uses its own scheme. Adjust trusted deployment ingress rather than exposing the internal listener.

Both listeners use the same routes. Authentication cache TTL is 30 seconds; its key isolates audience, original
method, Origin, full Cookie, Authorization and both actor-selection headers. Angie forwards method/body/query and
Upgrade, strips external cookies/actor/internal headers for receivers, and preserves Accounts authentication.
`/accounts/v0/internal/` is closed on both listeners. Unsafe cookie-authenticated requests require an allowed Origin;
CORS remains in receivers, anonymous preflight is allowed, and WebSockets authenticate once at handshake.

## Release order

1. Deploy Accounts with Ed25519 keys, the token exchange (including old JWTs), sessions and API keys.
   Once the public development keys are available, run `uv run -m scripts.sync_dev_jwks` in each repository and review the public files.
2. Issue each service and bot its own API key. Configure its outgoing scopes and set the root environment.
3. Release Angie and the new services together. Only the gateway should be reachable externally.
4. Move the website to cookies and reissue Room TV keys. Monitor old credential use in Accounts.
   Remove the old exchange in Accounts after clients have migrated. Services need no further change.


## Gateway tests

Use an isolated test database and point `SETTINGS_PATH` at the test settings. The normal suite skips Angie.
To test both listeners against simulated Accounts and upstream services on loopback ports 18980–18982:

```bash
docker compose -p gateway-stage1-tests -f tests/gateway/compose.yaml up -d --wait
GATEWAY_TESTS=1 uv run -m pytest tests/gateway/test_gateway.py -q
```

## Development

### Set up for development

1. Install [uv](https://docs.astral.sh/uv/) and [Docker](https://docs.docker.com/engine/install/)
2. Install dependencies:
   ```bash
   uv sync
   ```
3. Prepare for development (read logs in the terminal):
   ```bash
   uv run -m src.prepare
   ```
   > Follow the provided instructions (if needed).
4. Start development server:
   ```bash
   uv run -m src.api --reload
   ```
   > Follow the provided instructions (if needed).
5. Open in the browser: http://localhost:8002.
   > The api will be reloaded when you edit the code

For authentication and local login setup, see [Local Accounts](#local-accounts).

> [!TIP]
> Edit `settings.yaml` according to your needs, you can view schema in
> [config_schema.py](src/config_schema.py) and in [settings.schema.yaml](settings.schema.yaml)

**Set up PyCharm integrations**

1. Run configurations ([docs](https://www.jetbrains.com/help/pycharm/run-debug-configuration.html#createExplicitly)).
   Right-click the `__main__.py` file in the project explorer, select `Run '__main__'` from the context menu.
2. Ruff ([plugin](https://plugins.jetbrains.com/plugin/20574-ruff)).
   It will lint and format your code. Make sure to enable `Use ruff format` option in plugin settings.
3. Pydantic ([plugin](https://plugins.jetbrains.com/plugin/12861-pydantic)). It will fix PyCharm issues with
   type-hinting.
4. Conventional commits ([plugin](https://plugins.jetbrains.com/plugin/13389-conventional-commit)). It will help you
   to write [conventional commits](https://www.conventionalcommits.org/en/v1.0.0/).

### Deployment

We use Docker with Docker Compose plugin to run the service on servers.

1. Copy the file with environment variables: `cp .example.env .env`
2. Change environment variables in the `.env` file
3. Copy the file with settings: `cp settings.example.yaml settings.yaml`
4. Change settings in the `settings.yaml` file according to your needs
   (check [settings.schema.yaml](settings.schema.yaml) for more info)
5. Install Docker with Docker Compose
6. Run the containers: `docker compose up --build --wait`
7. Check the logs: `docker compose logs -f`

## FAQ

### Be up to date with the template!

Check https://github.com/one-zero-eight/fastapi-template for updates once in a while.

### How to update dependencies

1. Run `uv sync --upgrade` to update uv.lock file and install the latest versions of the dependencies.
2. Run `uv tree --outdated --depth=1` will show what package versions are installed and what are the latest versions.
3. Run `uv run prek auto-update`

Also, Dependabot will help you to keep your dependencies up-to-date, see [dependabot.yaml](.github/dependabot.yaml).

### How to dump the database

1. Dump:
   ```bash
   docker compose exec db sh -c 'mongodump "mongodb://$MONGO_INITDB_ROOT_USERNAME:$MONGO_INITDB_ROOT_PASSWORD@127.0.0.1:27017/db?authSource=admin" --db=db --out=dump/'
   ```
2. Restore:
   ```bash
   docker compose exec db sh -c 'mongorestore "mongodb://$MONGO_INITDB_ROOT_USERNAME:$MONGO_INITDB_ROOT_PASSWORD@127.0.0.1:27017/db?authSource=admin" --drop /dump/db'
   ```

## Contributing

We are open to contributions of any kind.
You can help us with code, bugs, design, documentation, media, new ideas, etc.
If you are interested in contributing, please read
our [contribution guide](https://github.com/one-zero-eight/.github/blob/main/CONTRIBUTING.md).
