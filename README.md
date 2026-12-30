# owl plugin

owl is a deployment platform that releases applications to Kubernetes through
ArgoCD: release deployments, pull-request previews, persistent apps, stacks of
apps, and their databases and services. owl has an MCP server. This plugin
connects a coding harness to it — Claude Code, Grok, or another harness that
runs the plugin's MCP server — and adds five skills and a check:

- **Prepare a project for owl.** The assistant reads your repository and writes
  its `.owl-manifest.yaml` (the apps, their databases and services, the names
  of their secrets, env, resources, scheduled jobs). owl checks the file. After
  you agree, it commits the file and imports it into owl. You then approve the
  proposals in owl. If owl already runs the repository, it starts from owl's
  own export of its configuration instead, and offers it as owl's pull request
  or as a commit.
- **Deploy.** Deploy a release, redeploy, or stop a deployment. The assistant
  always shows what it will do and asks you first.
- **Configure.** Change an application's custom domains and plain environment
  variables, then roll the change out. Secret values stay in owl.
- **Status.** What runs where, whether it is healthy, what an application
  writes to its logs, and owl's readiness checks, with what to do about a
  failing one.
- **Database tunnel.** Open a time-limited tunnel from this computer to a
  PostgreSQL, MySQL or MS SQL Server database owl knows, or to a Garage (S3)
  storage, a Redis, a RabbitMQ, an Elasticsearch or the web UI of a Mailpit owl runs, use it, and close it. The tunnel token and the
  temporary password (for Garage: the temporary secret key) stay on this computer. Needs
  Python 3.8 or newer here. In Claude Code it uses the plugin's settings; in
  Grok and elsewhere the address and the token in a file of yours (see
  [The database tunnel](#the-database-tunnel)).
- **A manifest check after every edit.** When a file named `.owl-manifest.yaml`
  is written or edited, the plugin asks owl to check it and reports any error
  at once.

See [Privacy](#privacy) for what the plugin sends and where.

## Requirements

- Claude Code or Grok, with plugin support, on Linux, macOS, Windows or WSL.
  Both talk to owl's MCP endpoint over HTTPS directly: **nothing else is
  installed** for preparing, deploying, configuring and status. Another harness
  works when it can reach an HTTP MCP server with a header, or start
  `scripts/owl_mcp.py` (a stdio bridge, needs Python).
- Only for the **database tunnel**: Python 3.8 or newer (standard library
  only; on Windows `py -3` or `python`), and a client for the database if the
  assistant is to run queries (`psql`, `mysql` or `sqlcmd`; any GUI client works
  too). A Garage storage needs no client: `scripts/owl_s3.py` lists, downloads
  and uploads its files with Python alone (the AWS CLI works too). Neither does
  a Redis: `scripts/owl_redis.py` sends it commands (`redis-cli` works too), nor
  a RabbitMQ: `scripts/owl_rabbitmq.py` works with its queues, nor an
  Elasticsearch: `scripts/owl_es.py` searches and loads it over checked TLS. The
  tunnel skill checks this first and asks before it installs
  anything.
- Only for the **manifest check**, optional: `sh` and `curl` (Git Bash on
  Windows), and `jq` or `python3`. Without them the check is skipped.
- An owl installation, usually run by your platform team, that offers the
  manifest MCP tools (`get_manifest_schema`, `validate_manifest`,
  `import_manifest`, owl 1.0.47 or later); an older owl lacks them, and the deploy and status tools
  may still work. Generated secret values (`secrets[].generate` in the
  manifest) need owl 1.0.48 or later. Starting from owl's own export for a
  repository owl already runs needs an owl with the `get_manifest` tool
  (releases after 2026-12-07); with an older owl, Claude writes the file from
  the code. Changing an application's custom domains and environment
  variables, and rolling out a whole project environment, need an owl with the
  configuration tools (`get_application_settings`, `set_custom_domains`,
  `set_environment_variables`, `list_project_environments`,
  `deploy_project_environment` — owl 1.0.55 or later). Reading an application's
  logs needs an owl with the `get_deployment_logs` tool (newer than 1.0.69) and
  a log source set in it (**Settings → Log viewer (Loki)**, by a super-admin).
  You need its address and
  a personal API token (below).
- A **personal API token** from owl: **Settings → API tokens → New token**.
  Choose its scopes by what the assistant should be able to do:

  | The assistant should… | Scopes |
  |---|---|
  | only read and check manifests | `read` |
  | also deploy, redeploy and stop | `read`, `deploy` |
  | also import a manifest (prepare a project) | `read`, `write` (add `deploy` if it should deploy too) |

  Limit the token to some applications only if it never needs to import: an
  import names no application yet, so a limited token is refused it. Keep the
  lifetime short (owl's default is 90 days). owl shows the token once.
- **A role on the applications** you want Claude to see — see
  [Access in owl](#access-in-owl). A token alone is not enough.
- For the manifest check (optional): `curl`, and `jq` or `python3`. Without
  them the check is skipped silently.

## Access in owl

The token acts as your owl account. It reaches only the applications your
account holds a **role** on, whatever scopes the token has. Without a role,
Claude finds no application, and calls about one answer 403 or 404.

**Where a role is given** (in owl's web interface):

- **One application:** open the application, tab **Access**, choose the user in
  **Add user…**, choose **Member** or **Admin**, then **Grant**.
- **All applications of a project:** **Projects** → the project → section
  **Members** → **Add user…** → role → **Add**. The role then counts for every
  application of the project, also for applications added later.

**Who gives it:** a **super-admin** adds a user in both places. An admin of the
application or of the project can change or remove a role that is already
there, but cannot add a new user. If you are not a super-admin, ask your owl
administrator for the role.

**A super-admin needs a role too.** In the browser a super-admin sees every
application without one. A token is never a super-admin: it sees only the
applications its account holds a role on. So a super-admin gives their own
account a role in the same two places (owl lists super-admins there, marked
"(super-admin)"; an older owl does not list them yet — then another super-admin
gives the role).

**Which role:**

| Claude should… | Role on the application | Token scopes |
|---|---|---|
| read status, deployments, logs and readiness | Member | `read` |
| deploy, redeploy and stop | Member | `read`, `deploy` |
| roll out a project environment | a role on every application of the environment (Admin of the project for a protected one) | `read`, `deploy` |
| change custom domains and environment variables | Admin | `read`, `write` |
| import a changed manifest of a repository owl already runs | Admin of every application of that repository | `read`, `write` |
| import a manifest of a **new** project | none needed to import (see below) | `read`, `write` |

A protected project environment accepts stops and deploys only from the
project's admins.

**A new project.** Claude can import the manifest with any account that has a
`write` token. But only the person who imported it approves the proposals in
owl, and creating a new application needs a super-admin. So if you are not a
super-admin, your import cannot be finished: ask a super-admin to prepare the
project with their own token (or to start it in owl's onboarding). After the
approval, **the new application holds no role for anyone**. The super-admin
then gives roles to the people who work on it, and to their own account if
they use Claude with it too.

## Install

In Claude Code:

```text
/plugin marketplace add expertni-sluzby/owl-plugins
/plugin install owl@owl-plugins
```

Claude Code asks for two settings:

| Setting | Value |
|---|---|
| `owl_url` | Your owl's address, without a trailing slash, for example `https://owl.example.com`. Use `https://`: over `http://` the token travels in clear text. |
| `owl_token` | Your personal API token, `owl_pat_…` |

Run `/reload-plugins` if Claude Code asks for it (a shell install loads at the
next start), then check: `/mcp` lists
`plugin:owl:owl` as connected. Ask "which applications do I have in owl?". An
empty answer means your account holds no role yet: see
[Access in owl](#access-in-owl).

From a shell instead:

```bash
claude plugin marketplace add expertni-sluzby/owl-plugins
claude plugin install owl@owl-plugins \
  --config owl_url=https://owl.example.com \
  --config owl_token=owl_pat_…
```

A shell command line can land in your shell history. To keep the token out of
it, install without `--config owl_token=…` and set the token afterwards with
`/plugin configure owl@owl-plugins` inside Claude Code.

To change the address or the token later (for example when the token expires):
`/plugin configure owl@owl-plugins` (or **Configure options** on the plugin in
`/plugin`), then restart Claude Code.

### Install in Grok

owl has no OAuth login. `grok mcp login owl` cannot connect, and Grok then
reports that the server does not support OAuth. Set the address and the token
in the environment instead, with no trailing slash and no `/api/mcp` on the
address:

```bash
export OWL_URL=https://owl.example.com
export OWL_TOKEN=owl_pat_…
```

Install this plugin from the marketplace (or `grok plugin install <path> --trust`)
and start Grok from a shell where those two variables are set. Then
`grok mcp doctor owl` should report a healthy handshake. A value saved in
Claude Code's plugin settings is not visible to Grok; Grok reads `OWL_URL` and
`OWL_TOKEN` only.

## Using it in each harness

The skills are the same everywhere. The harness only differs in where the
address and the token come from, and in the name it shows for a tool.

### Claude Code

1. Install from the marketplace, as above.
2. Set `owl_url` and `owl_token` with `/plugin configure owl@owl-plugins`.
   Claude Code stores them and fills them in for the MCP server, the manifest
   check and the database tunnel. You do not export `OWL_URL` or `OWL_TOKEN`,
   and you write no settings file.
3. Restart Claude Code, or run `/reload-plugins` when it asks.
4. Ask in a normal sentence, for example "which of my applications are
   running in owl?". Claude Code lists the tools as
   `mcp__plugin_owl_owl__list_applications`. The skill text uses the short
   name `list_applications`.

The database tunnel uses the same settings. Claude Code gives them to hooks,
not to the commands Claude runs, so a hook of the plugin copies them for the
tunnel; see [How the settings reach owl](#how-the-settings-reach-owl).

### Grok

Grok has no plugin settings screen and does not read Claude Code's settings.

1. In the shell that starts Grok:

   ```bash
   export OWL_URL=https://owl.example.com
   export OWL_TOKEN=owl_pat_…
   ```

   One owl installation per shell. A second installation is a second shell
   with a different pair. Do not run `grok mcp login`.
2. `grok plugin install` the marketplace or a local checkout, with `--trust`.
3. Quit Grok and start it again from that same shell. A session that was
   already open does not see the new environment or a newly installed plugin.
4. `grok mcp doctor owl` should report a healthy handshake. In the session the
   tools are named `owl__list_applications`.

The database tunnel reads `OWL_URL` and `OWL_TOKEN` from that environment, or
from the settings file in [The database tunnel](#the-database-tunnel).

### Another harness

1. If it speaks HTTP MCP: point it at `<owl>/api/mcp` with the header
   `Authorization: Bearer <token>`, as `grok.mcp.json` does with `${OWL_URL}`
   and `${OWL_TOKEN}`. owl's endpoint is stateless Streamable HTTP with no
   OAuth.
2. If it can only start a stdio server: run
   `python3 -I scripts/owl_mcp.py` with `OWL_URL` and `OWL_TOKEN` in its
   environment. It needs Python 3.
3. For a database tunnel, run `scripts/owl_db_tunnel.py` the way the
   `database-access` skill describes.

### How the settings reach owl

- **Claude Code** reads `.mcp.json`: an HTTP server at
  `${user_config.owl_url}/api/mcp` with `Authorization: Bearer
  ${user_config.owl_token}`, filled in from the plugin settings. No local
  program runs.
- **Grok** reads `.grok-plugin/plugin.json`, which names `grok.mcp.json`: the
  same server with `${OWL_URL}` and `${OWL_TOKEN}` from Grok's environment.
- **The manifest check** (a hook) gets the plugin settings from Claude Code as
  `CLAUDE_PLUGIN_OPTION_OWL_URL` / `…_TOKEN`, and otherwise reads `OWL_URL`
  and `OWL_TOKEN`. A plugin setting is never replaced by a leftover variable.
- **The database tunnel** is a command the assistant runs, and Claude Code
  does not give such a command the plugin settings. Just before Claude runs
  `scripts/owl_db_tunnel.py`, the hook `scripts/tunnel-credentials.sh` copies
  them into `credentials.env` in Claude Code's data folder of this plugin
  (`~/.claude/plugins/data/owl-owl-plugins/`), readable only by you and
  rewritten before every run, so a changed token applies at once. The skill
  passes that folder to the script. The token is not put into the environment
  of other commands. The hook runs in `sh` (Git Bash on Windows) before a Bash
  command, and as PowerShell before a PowerShell command. In Grok and
  other harnesses the tunnel reads `OWL_URL` and `OWL_TOKEN` from the
  environment, and otherwise from its settings file.

The token is never placed on a command line.

## The database tunnel

The tunnel runs on your computer: `scripts/owl_db_tunnel.py` asks owl for the
access, opens owl's seal over the tunnel token and the temporary password with
your personal token, and starts a small bridge of its own (a WebSocket client
in Python's standard library) on `127.0.0.1`. The password goes into a file
only you can read; the chat sees the port, the account and a connect command.
Closing revokes the access and stops the bridge; the bridge also stops when
the access expires.

**What it needs, once:**

1. Python 3.8 or newer. Windows: `winget install --id Python.Python.3.13 -e`,
   then the command is `py -3`. macOS: `xcode-select --install` or
   `brew install python`. Debian, Ubuntu, WSL: `sudo apt install python3`.
2. In Claude Code, nothing: the tunnel uses the plugin's settings. In Grok
   and other harnesses, or when Claude Code's hooks are off, the address and
   the token in a settings file only you can read, two lines:

   ```text
   OWL_URL=https://owl.example.com
   OWL_TOKEN=owl_pat_…
   ```

   | System | File |
   |---|---|
   | Linux, macOS, WSL | `~/.config/owl/env` (or `$XDG_CONFIG_HOME/owl/env`), `chmod 600` — a file others can read is refused |
   | Windows | `%APPDATA%\owl\env` (your profile is private to you) |
   | anywhere | the path in `OWL_CONFIG_FILE` |

   To write it without the token landing in your shell history, run this in
   your own terminal (Linux, macOS, WSL):

   ```bash
   mkdir -p ~/.config/owl && umask 077 && read -rp 'OWL_URL: ' u && read -rsp 'OWL_TOKEN: ' t && printf 'OWL_URL=%s\nOWL_TOKEN=%s\n' "$u" "$t" > ~/.config/owl/env && echo
   ```

   `OWL_URL` and `OWL_TOKEN` exported in the environment win over the file.
   That works too, but then every command of the session can read the token.
3. A client, if the assistant is to run queries: `psql`, `mysql` or `sqlcmd`.
   Any other program can connect to the printed local port instead.

**A Garage storage (S3).** The same `open` with a Garage service's target
gives a local S3 endpoint and, with a level, a temporary access key: READ
reads, WRITE also writes and deletes, OWNER also changes bucket settings; no
level creates a bucket. `scripts/owl_s3.py <access id> ls | get | put | rm |
head | buckets` uses it with Python's standard library only. The secret key
stays in the access's own folder, together with an AWS CLI profile for this
access (`awsCli` in the answer). Garage itself refuses the key when the access
ends.

**A Redis.** The same `open` with a Redis service's target gives a local Redis
port and, with a level, a temporary Redis user: READ reads and scans, WRITE also
writes and deletes keys (no scripts, no flushes), OWNER every data command; no
level reaches the server's administration. `scripts/owl_redis.py <access id>
<COMMAND> …` sends one command and prints the reply as JSON, and `scan` lists
keys without `KEYS`. The password stays in the access's own folder, together
with a `redis-cli` wrapper for this access (`redisCli` in the answer). owl
deletes the user when the access ends.

**A RabbitMQ.** The same `open` leads to its AMQP port (local 15673), or with
`"endpoint":"MANAGEMENT"` to its web management (local 16672), and a level
gives a temporary RabbitMQ user: READ sees queues and counts but no message,
WRITE also gets, publishes and purges, OWNER also declares and deletes queues
and exchanges; no level reaches users or policies. Over the management,
`scripts/owl_rabbitmq.py <access id> queues | peek | publish | purge | api …`
works with Python alone (`peek` puts the messages back). For AMQP, the full
URL with the password is in a file of the access (`amqpUrlFile`) for your own
client. owl closes the user's connections and deletes the user when the
access ends.

**An Elasticsearch.** The same `open` leads to its HTTPS API (local 19200), and
a level gives a temporary API key: READ searches and reads, WRITE also writes
documents (no index created), OWNER also creates and deletes indices; no level
reaches users, keys or the cluster's settings. The connection is TLS to the
cluster through the tunnel: owl names the cluster's certificate authority and
the name its certificate carries, `open` keeps the authority in the access's
`ca.pem`, and `scripts/owl_es.py <access id> indices | search | get | count |
bulk | api …` checks the certificate against both, with Python alone. The key
stays in the access's own folder, together with a curl config for this access
(`curl` in the answer). The key expires with the access, and owl invalidates
it when the access ends.

**A Mailpit.** The same `open`, without a level, leads to the web UI of a
Mailpit owl provisioned (owl 1.0.85 or later), owl's mail catcher for a test
environment, from local port 18025. Mailpit has no accounts: open `web`
(`http://127.0.0.1:<localPort>/`) in a browser, with no login; `connect` is a
curl of its API. Everyone who holds the tunnel reads and may delete
every caught message.

`python3 -I scripts/owl_db_tunnel.py check` (on Windows `py -3 -I …`) reports
what is missing without showing the token; the skill runs it first. The
tunnel's state lives in `$XDG_RUNTIME_DIR/owl-db-tunnels` when that directory
exists, otherwise `~/.local/state/owl/db-tunnels`, and on Windows
`%LOCALAPPDATA%\owl\db-tunnels`; `OWL_TUNNEL_STATE_DIR` overrides it. An
`HTTPS_PROXY` is used for the tunnel too.

Ask "open a read-only tunnel to the database of `shop` for one hour". The
assistant shows the database, the level and the duration and waits for a yes.
Say when you are finished and it closes the access.

## Updating

Auto-update is off by default for a third-party marketplace like this one.

- **Turn it on:** run `/plugin`, go to the **Marketplaces** tab, select
  `owl-plugins` and turn auto-update on. Claude Code then refreshes the
  marketplace after a session starts and updates the plugin; run
  `/reload-plugins` when it says `Plugin updated`, or restart.
- **Update now:** in `/plugin`, open `owl` on the **Installed** tab and choose
  **Update now** (or, on the **Marketplaces** tab, **Update marketplace**). From
  a shell: `claude plugin update owl@owl-plugins`.

`claude plugin marketplace update` alone refreshes the listing but leaves the
installed plugin at its version. See `CHANGELOG.md` for what changed.

## What to ask

- "Prepare this project for owl." (needs `write` for the import)
- "Which of my owl applications are running, and are they healthy?"
- "Why did the last deployment of `shop` fail?"
- "What does `shop-api` still need before it can deploy?"
- "Deploy the latest release of `shop` to the default environment." (needs
  `deploy`)
- "Redeploy `shop-api`." / "Stop the preview of pull request 42."
- "Move `shop-frontend` to the domain `shop.example.com`." / "Set
  `LOG_LEVEL` of `shop-api` to `DEBUG`." (needs `write` and Admin)
- "Roll out the `internal` environment of the `shop` project." (needs
  `deploy`)
- "Open a read-only tunnel to the database of `shop` for one hour, then close
  it." (needs `write` and Admin; Python and the settings file of
  [The database tunnel](#the-database-tunnel))

## The skills

| Skill | What it does |
|---|---|
| `/owl:prepare` | For a repository owl already runs: reads owl's own export of the manifest (`get_manifest`), shows what owl holds that a manifest does not carry, compares it with the repository's file, and adds or updates the file through owl's pull request (`open_manifest_pull_request`, needs `write` and Admin of every application of the repository) or a local commit, with your consent. What the code suggests beyond owl's export is listed for you to decide. Otherwise: writes `.owl-manifest.yaml` from the code, validates it with owl until it is valid, shows it to you, commits it to the default branch with your consent (through a pull request where your repository works that way), imports it, and gives you the review URL. Tells you which secret values owl will generate and which you will type at approval. |
| `/owl:deploy` | Deploys a release, redeploys or stops a deployment, or rolls out a whole project environment. Shows the application, release, environment and instance first and waits for your yes. |
| `/owl:configure` | Changes an application's custom domains (and whether owl's generated address is still served) and its plain environment variables, after showing the change and getting your yes, then offers the rollout. Never a secret value: those stay on the application's Secrets tab in owl. |
| `/owl:status` | Lists applications and their running deployments, health, logs and readiness checks, and explains what to do about a failing check. Says whether the repository's manifest still matches what owl runs. |
| `/owl:database-access` | Opens a temporary tunnel from this computer to a PostgreSQL, MySQL or MS SQL Server database, then closes it. Asks for the database, the level and the duration first. The password stays in a local file and is not shown in the chat. |

Claude also uses the skills on its own when your request matches. The detailed
manifest guidance is in [`skills/prepare/reference.md`](skills/prepare/reference.md).

## The manifest check (hook)

After each **Write** or **Edit** of a file named `.owl-manifest.yaml`, the
script `scripts/validate-manifest.sh` sends the file to owl
(`POST <owl>/api/manifest/validate`, needs only `read`; owl stores nothing):

- valid: nothing is shown;
- invalid: Claude gets each error (field, line, message) and fixes it;
- 401 or 403: Claude gets one short hint about the token;
- a file over 64 KiB (owl's limit): Claude is told, and the file is not sent;
- owl unreachable, a timeout (10 seconds), any other answer, no settings, or no
  `curl` / `jq` / `python3`: nothing happens. The check never blocks your work.

The script takes the address and the token from the plugin settings when they
are set, and otherwise from `OWL_URL` and `OWL_TOKEN`.
It sends only to an `https://` address (or `http://` on this machine's own
loopback, `127.0.0.1`, `localhost` or `[::1]`), never follows a redirect,
ignores `~/.curlrc`, and skips a manifest that is a symlink (it could point at
any file). It never prints the token and passes it to `curl` in a private
temporary file, not on the command line. Without `jq` it uses
`scripts/manifest_json.py` with `python3`. Tests: `sh tests/hook-test.sh` (a
local stub of owl; needs `python3`, `curl` and `jq`) and
`python3 tests/mcp-proxy-test.py` (the HTTP configs of Claude Code and Grok,
and the stdio bridge; uses `grok` when it is on `PATH`) and
`python3 tests/db-tunnel-test.py` (the database tunnel, end to end against a
local WebSocket stand-in of owl). CI (`.github/workflows/tests.yml`) runs them
on Linux, and the tunnel and bridge tests on Windows too.

## Troubleshooting

| Answer | Meaning |
|---|---|
| 401 | The token is missing, wrong, expired, suspended or revoked. Create a new one and set it with `/plugin configure owl@owl-plugins`. |
| 403 | The token lacks the scope the tool needs, or is limited to other applications, or your account holds no role (or not the needed role) on the application. See [Access in owl](#access-in-owl). |
| An empty application list | Your account holds no role on any application, or the token is limited to applications that no longer exist. A super-admin's token too sees only applications its account holds a role on. A super-admin gives roles on the application's **Access** tab or in **Projects → the project → Members** — see [Access in owl](#access-in-owl). |
| An application you know is missing from the list | Your account holds no role on it (or on its project). Same fix. |
| `import_manifest`: 400 | The repository is not a GitHub repository; name it `owner/repo` or by its GitHub URL. |
| `import_manifest`: 403 | The token lacks `write` or is limited to applications; or owl already runs the repository (the import is then a change plan) and you are not an admin of every one of its applications. |
| Approving the new application in owl fails: "Super admin role required" | Creating an application needs a super-admin, and only the person who imported approves. A super-admin imports the project instead — see [Access in owl](#access-in-owl). |
| `import_manifest`: 404 | The repository has no `.owl-manifest.yaml` on its default branch (a file on another branch, or in an unmerged pull request, is not read). |
| `import_manifest`: 422 | The manifest does not validate; run `validate_manifest` on it. |
| `import_manifest`: 409 | owl cannot start an onboarding now (a `/setup` item is missing), owl could not read the repository, or an application name in the manifest is taken. |
| `/mcp` shows `owl` failed to connect | In Claude Code, check `owl_url` (no trailing slash, no `/api/mcp` at the end). In Grok, check `OWL_URL` the same way, and that `OWL_TOKEN` is set in the environment Grok was started from. |
| Tunnel: "the owl plugin has no address and token in Claude Code" | Set them with `/plugin configure owl@owl-plugins`. |
| Tunnel: "Claude Code did not hand the plugin's settings to the tunnel" | The plugin's hook did not run: hooks are off (`disableAllHooks`), or Claude Code is older than the plugin. Write the settings file of [The database tunnel](#the-database-tunnel). |
| Tunnel: "no address and token for the tunnel" (Grok, another harness) | Export `OWL_URL` and `OWL_TOKEN`, or write the settings file of [The database tunnel](#the-database-tunnel). |
| Tunnel: "… can be read by other users" | `chmod 600` the settings file. |
| Tunnel: `CERTIFICATE_VERIFY_FAILED` on macOS | Python from python.org: run "Install Certificates.command" in its folder under Applications. |
| Tunnel: "owl refused the tunnel (HTTP 401)" | The access ended, was revoked, or the feature was switched off meanwhile. Open a new one. |
| `/mcp`: "Server rejected the configured Authorization header (HTTP 401)" | The token is wrong, expired or revoked. Set a new one with `/plugin configure owl@owl-plugins` and restart. Claude Code does not fall back to OAuth, and owl has none. |
| `MCP server 'owl' does not support OAuth` | Grok was asked to sign in with OAuth (`grok mcp login owl`, or `i` in `/mcps`). owl has no OAuth. Set `OWL_URL` and `OWL_TOKEN` and do not run `grok mcp login`. |
| No owl tools at all | The plugin is not enabled, or the harness was not restarted after install or configure. |

owl accepts only a personal API token on its MCP endpoint: a browser session is
refused (403), an anonymous call too (401). owl offers no OAuth login.

## Security

- The token is a `sensitive` setting: it is stored by Claude Code in secure
  storage (the macOS Keychain, or a user-only credentials file on Linux and
  Windows), not in settings.json. With Claude Code 2.1.337 on Linux without a
  keyring we saw it in `.credentials.json` in Claude Code's configuration
  directory. For the database tunnel the plugin keeps a copy in
  `credentials.env` in its data folder, readable only by you, the same way
  (on macOS that copy is a file, not the Keychain).
  `claude plugin uninstall` removes the folder, unless you pass `--keep-data`.
- Never commit the token or put it in a project's `.mcp.json`. This plugin's
  `.mcp.json` holds only placeholders. In Grok the token stays in `OWL_TOKEN`
  in the environment, not in `config.toml`.
- The token acts as you, cut to its scopes. Every tool call is audited in owl.
  Give it only the scopes you need and a short lifetime; suspend or revoke it in
  owl when you no longer need it.
- No secret value passes through the chat. The manifest holds only secret
  NAMES. You type secret values in owl when you approve the proposals, and owl
  can generate some values itself. No owl tool returns a secret value. A
  database tunnel's token and password are sealed to your personal API token
  and opened only by `scripts/owl_db_tunnel.py` on this computer.
- owl refuses a manifest that contains anything that looks like a credential,
  without quoting it back.

## Privacy

The plugin sends data only to the owl address you configure: the MCP tool
calls the harness makes, and the text of `.owl-manifest.yaml` after each edit
(the manifest check), and the database-access calls and tunnel traffic of
the tunnel skill. It sends nothing to the plugin's authors or to anyone
else. Claude Code stores the two plugin settings (`owl_url` and `owl_token`)
in its own secure storage. Grok stores nothing: it reads `OWL_URL` and
`OWL_TOKEN` from the environment you exported. In Claude Code the database
tunnel reads them from the copy its hook keeps in the plugin's data folder;
elsewhere from the environment or from the settings file you wrote. What owl does with the calls is
up to the owl installation you use; owl audits every tool call made with your
token.

owl answers a log request with the application's own log lines, so they reach
your assistant and the model provider it uses. owl masks what is shaped like a
credential; other private data in the lines is not masked.

## Trademarks

Claude and Claude Code are trademarks of Anthropic, PBC. Grok is a product of
xAI. This plugin is made by expertni-sluzby and is not made, endorsed or
supported by Anthropic or xAI.

## License

MIT — see [`LICENSE`](LICENSE).
