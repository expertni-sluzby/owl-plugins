# Changelog

## 0.23.0

- `prepare` knows a service's `exposure` (owl 1.0.86 or later): `public` on a
  provisioned Garage makes owl serve its S3 API over HTTPS on its own host, and
  every app that uses it gets `<PREFIX>_PUBLIC_ENDPOINT` (`https://<host>`, no
  credential). `prepare` offers it only when the user asks for links to the
  storage that people outside the cluster open, and names owl's documented
  risk; a super-admin approves the card.

## 0.22.0

- `prepare` knows the `mailpit` engine (owl 1.0.85 or later): Mailpit, a mail
  catcher for a test environment. owl never proposes it from the code, so
  `prepare` offers it only when the code sends mail and the user wants a test
  environment's e-mails caught, never for production. It has no credentials:
  an app gets only its host, SMTP port and URL, and talks plain SMTP without
  TLS or a login. It is no declined engine and no chart component.
- `database-access` opens the web UI of a Mailpit owl provisioned: no level
  and no account, and the user opens `http://127.0.0.1:<localPort>/` in a
  browser. `owl_db_tunnel.py` knows the engine: its local port starts at
  18025 (never Mailpit's own 8025), `web` is the browser address, `connect` a
  curl of `/api/v1/messages?limit=20`, and its note says that there is no
  account, that everyone who holds the tunnel can read and delete every
  message, and that only `127.0.0.1` and `localhost` are answered.

## 0.21.0

- `prepare` tells the user that a multi-line secret value, such as a PEM
  private key, is pasted as it is: owl 1.0.84 or later keeps its line breaks
  on the Secrets tab and at approval; an older owl breaks it.
- Correction: 0.20.0 named owl 1.0.82 for `owl.secretRevisions`. That version
  was never released; the revisions came with owl 1.0.83.

## 0.20.0

- `prepare` and `status` explain `owl.secretRevisions` (owl 1.0.82 or later):
  a pod reads its Secret only at start, so an own chart puts owl's revision of
  the Secret into a pod annotation of each component that reads it, and the
  pods roll when a value changed in owl. Never a checksum of owl's ciphertext,
  which changes at every deploy.

## 0.19.0

- `prepare` knows `chart.secretTargets` (owl 1.0.80 or later): an app with its
  own chart names the Secrets the chart renders per component, each with its
  keys, and owl merges the secrets it holds into them key by key over what the
  repository sealed itself.
- `status` explains the `CHART_SECRET_TARGETS` readiness check, and the
  `APP_SECRETS` check as owl 1.0.79 reports it: for an app with its own chart
  owl reads the chart's templates and says when they never read the sealed
  secrets (`appSecrets` or the Secrets tab's Helm values path), so the values
  would reach no pod.

## 0.18.0

- `prepare`, `configure` and `status` describe owl 1.0.78's two layers for
  `chart.valuesFile`: the repository's file is the base and owl's Chart tab
  holds an override merged on top of it. `set_environment_variables` writes
  that override (a removed entry of the file becomes `NAME: null`) and no
  longer meets a 409. `status` explains the `CHART_VALUES_FILE` readiness
  check.
- `deploy` and `status` know owl 1.0.78's `argocdSync` on a deployment: a
  `DEPLOYED` answer with `argocdSync` `PENDING` is not finished, so `deploy`
  follows it until Argo CD synced it or the deployment failed, and then quotes
  Argo CD's message. `status` explains each `argocdSync` value and the warning
  `HTTP_STATUS`. For `TLS_CERTIFICATE` it quotes cert-manager's reason, sends
  the user to DNS only for a DNS reason, and explains the Argo CD
  `resource.exclusions` setting that hides the reason.

## 0.17.0

- `prepare` knows `chart.valuesFile` (owl 1.0.77 or later): an app with its
  own chart names the values file of its repository, and owl reads it at each
  release's commit instead of a template copied into the Chart tab.

## 0.16.0

- `prepare` knows the `clamav` engine (owl 1.0.76 or later): ClamAV's clamd
  for virus scanning as a provisioned service, a declined engine or a chart
  component. It has no credentials: an app gets only its host, port and URL.

## 0.15.0

- `prepare` knows `chart.pullSecrets` (owl 1.0.74 or later): an app whose own
  chart runs pods in further namespaces (a builds namespace, for example) names
  them, and owl seals a pull-only credential of the app's Harbor project for
  each of them at every deploy.

## 0.14.0

- `prepare` knows `release: {trigger: webhook}` (owl 1.0.71 or later): the
  repository's own CI builds the images and reports each release to owl's
  release webhook, and owl proposes no workflow of its own.
- `prepare` passes the repository to `validate_manifest` (owl 1.0.72 or
  later), so owl reports before the commit what its cluster lacks for the
  project (operators, kinds its Argo CD project does not allow), also for an
  app with its own chart.

## 0.13.0

- Skill `status` reads an application's logs (`get_deployment_logs`): when a
  container crashes or restarts, the assistant finds the cause in the last lines
  instead of sending you to owl. It needs only the `read` scope and the Member
  role. owl masks what is shaped like a credential. Needs an owl newer than
  1.0.69 with a log source set; with an older owl the skill says so.

## 0.12.0

- A Redis or a RabbitMQ that the project's own chart runs opens like the
  chart's PostgreSQL: the tunnel only, to the port owl recorded for it (a
  RabbitMQ's AMQP port; its web management only for a RabbitMQ owl runs), with
  no user from owl. Needs an owl newer than the one that added Elasticsearch.
- Every access without an account now says so in its `note`, and whose
  credentials log in: the project's own for a component of its chart. A Redis
  access without a user no longer points at `owl_redis.py` or a user of the
  access, and an AMQP access without a user no longer names a URL file it does
  not write; its `client` is null (`owl_rabbitmq.py` speaks only the web
  management).

## 0.11.0

- Elasticsearch through the same tunnel. An owl that answers an access with
  its TLS details (`tls`, newer than the one that added RabbitMQ) opens an
  access to an Elasticsearch service it runs: the local port 19200 leads to its
  HTTPS API, and a level gives a temporary API key (READ, WRITE, OWNER; never
  users, keys or cluster settings) that expires with the access. `open` writes
  the cluster's certificate authority (`ca.pem`), the key (`es.json`) and a curl
  config (`curl.cfg`) into the access's own folder and never prints the key.
- New `scripts/owl_es.py`: an HTTPS client with no dependencies that connects to
  127.0.0.1 and checks the cluster's certificate against owl's authority and the
  certificate's own name — `ping`, `indices`, `mapping`, `search`, `count`,
  `get`, `bulk`, `api`.

## 0.10.0

- RabbitMQ through the same tunnel. An owl that knows the access endpoint
  (`endpoint` in the request, newer than the one that added Redis) opens an
  access to a RabbitMQ service it runs: to its AMQP port (local 15673), or with
  `"endpoint":"MANAGEMENT"` to its web management (local 16672); a level gives
  a temporary RabbitMQ user (READ sees queues but no message, WRITE, OWNER;
  never users or policies). `open` writes the password into the access's own
  folder (`rabbitmq.json`, and for AMQP `amqp-url`, the full URL for your
  client) and never prints it.
- New `scripts/owl_rabbitmq.py`: a client of the management HTTP API with no
  dependencies — `queues`, `exchanges`, `bindings`, `vhosts`, `peek` (messages
  put back), `publish`, `purge`, `api`, and `ping` on either endpoint.

## 0.9.0

- Redis through the same tunnel. An owl newer than 1.0.60 opens an access to a
  Redis service it runs: the local port leads to Redis, and a level gives a
  temporary Redis user (READ, WRITE, OWNER; never the server's
  administration). `open` writes the user's password into the access's own
  folder (`redis.json`, and a `redis-cli` wrapper used by `redisCli`) and never
  prints it.
- New `scripts/owl_redis.py`: a client with no dependencies (Python's standard
  library, the Redis protocol) — one command per call with a JSON reply,
  `--raw` and `-` for binary values, `--db N`, and `scan`.
- `check` lists `redis-cli` among the clients; it is optional.

## 0.8.0

- Garage (S3) storage through the same tunnel. An owl newer than 1.0.59 opens an
  access to a Garage service it runs: the local port leads to its S3 API, and a
  level gives a temporary access key (READ, WRITE, OWNER; never bucket
  creation). `open` writes the key into the access's own folder (`s3.json`,
  and an AWS CLI profile used by `awsCli`) and never prints the secret.
- New `scripts/owl_s3.py`: a client with no dependencies (Python's standard
  library, AWS Signature V4) — `buckets`, `ls`, `get`, `put`, `rm`, `head`.
- `check` lists the AWS CLI (`aws`) among the clients; it is optional.

## 0.7.0

- Database tunnel in Claude Code: no second login. The tunnel uses the
  address and token from the plugin's settings (`/plugin configure`), like the
  MCP server. Claude Code gives these to hooks only, so a new `PreToolUse`
  hook (`scripts/tunnel-credentials.sh` before a Bash command, an inline
  PowerShell variant before a PowerShell command, so Windows without Git Bash
  works too; run only for the tunnel script)
  copies them into `credentials.env` in the plugin's data folder, readable
  only by the user, just before each run. The skill passes that folder as
  `--plugin-data`. The settings file stays for Grok and other harnesses.
- `check` reports `credentials: plugin` and `pluginSettings`, and a `fix`
  when nothing is set; a 401 with the plugin's token points at
  `/plugin configure`.
- The skill keeps its messages short: token scopes, the super admin switch
  and install steps are named only when a check or owl's answer shows they are
  the problem.

## 0.6.0

- Claude Code and Grok connect to owl over HTTP again, with nothing installed
  locally: Claude Code through `.mcp.json` and its plugin settings, Grok
  through `.grok-plugin/plugin.json` (`grok.mcp.json`) and `OWL_URL` /
  `OWL_TOKEN`. Python is no longer needed to use the plugin; on Windows the
  `python3` command of 0.4 and 0.5 often did not exist, and the plugin did not
  connect. `scripts/owl_mcp.py` stays for a harness that only starts stdio
  servers.
- Database tunnel:
  - The tunnel did not get the address and the token in Claude Code: the
    plugin settings reach the MCP server and hooks, never a command Claude
    runs. The script now reads `OWL_URL` and `OWL_TOKEN` from the environment
    or from a settings file only you can read (`~/.config/owl/env`,
    `%APPDATA%\owl\env`, or `OWL_CONFIG_FILE`), without exporting the token
    to the session.
  - No `websocat` any more: the script has its own WebSocket bridge (standard
    library). It honours `HTTPS_PROXY`, pings an idle connection, tries the
    tunnel once at open, and stops when the access expires.
  - WSL: a `XDG_RUNTIME_DIR` that does not exist no longer crashes the script;
    the state goes to `~/.local/state/owl/db-tunnels`.
  - Windows: `close` no longer fails on `os.killpg`, `status` no longer
    terminates the bridge, the bridge outlives the command that started it,
    the state lives in `%LOCALAPPDATA%`, and each connect command also comes
    in a PowerShell form (`connectPowerShell`; `sqlcmd` through a `.cmd`).
  - New `check` command, run first by the skill: Python, the settings file and
    its permissions, TLS to owl (with the macOS certificate hint), and which
    database clients are installed. The skill finds Python as `python3`,
    `python` or `py -3`, and offers install commands only with the user's yes.
  - The skill shows owl's `label` for a target (it said `targetLabel`).
- README: requirements per feature, and a section on the database tunnel.
- CI runs the tests on Linux and, for the tunnel and the stdio bridge, on
  Windows.

## 0.5.0

- README: how to use the plugin in Claude Code, in Grok, and in another
  harness, including a database tunnel.
- Skill `database-access`: open a temporary database tunnel on this computer,
  use it, and close it. owl seals the tunnel token and the temporary password
  to the personal API token. `scripts/owl_db_tunnel.py` opens the seal locally,
  starts `websocat`, and does not print either secret. Closing revokes the
  access and stops the bridge. `websocat` 1.14 or newer is required and is not
  downloaded automatically; the script prints one pinned install command and
  its checksum. Needs an owl that seals those credentials (`token = SEALED`
  on `POST /api/database-access`).

## 0.4.0

- The MCP connection is a small local bridge (`scripts/owl_mcp.py`) instead of
  a URL written with Claude Code's `${user_config.*}` placeholders. Claude
  Code still takes the address and the token from the plugin settings. Grok,
  and any other harness, uses `OWL_URL` and `OWL_TOKEN` from the environment.
  A configured plugin setting wins over those variables. owl has no OAuth
  login, and the bridge does not try one. Requires `python3`.
- The manifest check uses the same two sources, in the same order.
- Skills name each tool the way Claude Code and Grok each show it.

## 0.3.1

- Skill `configure`: a custom domain no longer gets an explicit certificate
  issuer unless the user asks for one. A domain whose issuer differs from the
  application's needs a separate ingress, which an application's own chart
  often cannot render, and the domain is then not served at all. After a
  domain change the skill checks the certificate the domain actually serves.

## 0.3.0

- New skill `configure`: reads an application's settings
  (`get_application_settings`) and changes its custom domains
  (`set_custom_domains`, including whether owl's generated address is still
  served) and its plain environment variables (`set_environment_variables`),
  each after showing the change and getting the user's yes. Secret values are
  never set here; they stay on the application's Secrets tab in owl. The skill
  then offers the rollout.
- Skill `deploy`: rolls out a whole project environment
  (`list_project_environments`, `deploy_project_environment`) after the user's
  yes.
- Needs owl 1.0.55 or later for these tools. With an older owl the skills say
  so and point to owl's web interface.

## 0.2.0

- Skill `prepare`: a new first step finds out whether owl already runs the
  repository (`list_applications`, matched by `owner/repo`). If it does, the
  skill starts from owl's own export of the manifest (`get_manifest`), shows
  what owl holds that a manifest does not carry, and acts on how the
  repository's file compares with it: add it, nothing to do, update it, import
  the repository's edits as changes for review, or replace an invalid file.
  owl's file is delivered through owl's pull request
  (`open_manifest_pull_request`) or a local commit, each with the user's OK.
  What the code suggests beyond owl's export is only listed; the user decides.
- Skill `status`: says whether the repository's manifest still matches owl
  (`get_manifest`), without showing the whole file unless asked.
- Needs an owl with the `get_manifest` tool (releases after 2026-12-07) for
  the new step. With an older owl the skill says so and writes the file from
  the code, as before.

## 0.1.1

- README: new section "Access in owl". A token reaches only the applications
  its account holds a role on, and is never a super-admin. The section says
  where a role is given (an application's Access tab, or a project's Members),
  who gives it, which role each task needs, and that a super-admin gives their
  own account a role too.
- README and the `prepare` skill: only the person who imported approves, and
  creating a new application needs a super-admin, so a new project is imported
  with a super-admin's token. A new application holds no role for anyone until
  one is given.
- Skills `status`, `deploy` and `prepare`: an empty application list or a 403
  now comes with where to fix it, not only "no grant".

## 0.1.0

First version.

- owl's MCP server (`POST <owl>/api/mcp`) connected from two install settings:
  `owl_url` and `owl_token`. The token is stored by Claude Code in secure storage
  (the macOS Keychain, or a user-only credentials file on Linux and Windows), not
  in settings.json.
- Skill `prepare`: writes `.owl-manifest.yaml` from the code, validates it with
  owl, commits it to the default branch with the user's consent, imports it and
  gives the review URL. Describes `secrets[].generate` for owl 1.0.48 or
  later.
- Skill `deploy`: deploy, redeploy and stop, each confirmed by the user first.
- Skill `status`: applications, running deployments, health, readiness checks
  and what to do about a failing one.
- Hook: checks `.owl-manifest.yaml` with owl after every Write or Edit; never
  blocks work when owl cannot be reached. It reads the address and token only
  from the plugin settings, sends only to `https://` (or the local loopback),
  skips a symlinked file and refuses a file over owl's 64 KiB limit.
