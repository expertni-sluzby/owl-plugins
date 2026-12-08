# owl plugin for Claude Code

owl is a deployment platform that releases applications to Kubernetes through
ArgoCD: release deployments, pull-request previews, persistent apps, stacks of
apps, and their databases and services. owl has an MCP server. This plugin
connects Claude Code to it and adds three skills and a check:

- **Prepare a project for owl.** Claude reads your repository and writes its
  `.owl-manifest.yaml` (the apps, their databases and services, the names of
  their secrets, env, resources, scheduled jobs). owl checks the file. After you
  agree, Claude commits it and imports it into owl. You then approve the
  proposals in owl. If owl already runs the repository, Claude starts from
  owl's own export of its configuration instead, and offers it as owl's pull
  request or as a commit.
- **Deploy.** Deploy a release, redeploy, or stop a deployment. Claude always
  shows what it will do and asks you first.
- **Status.** What runs where, whether it is healthy, and owl's readiness
  checks, with what to do about a failing one.
- **A manifest check after every edit.** When Claude writes or edits
  `.owl-manifest.yaml`, the plugin asks owl to check it and tells Claude about
  any error at once.

See [Privacy](#privacy) for what the plugin sends and where.

## Requirements

- Claude Code with plugin support.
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
  `deploy_project_environment` — owl 1.0.55 or later). You need its address and
  a personal API token (below).
- A **personal API token** from owl: **Settings → API tokens → New token**.
  Choose its scopes by what Claude should be able to do:

  | Claude should… | Scopes |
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
| read status, deployments and readiness | Member | `read` |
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

### How the settings reach owl

The plugin's `.mcp.json` uses the settings directly:
`"url": "${user_config.owl_url}/api/mcp"` and
`"Authorization": "Bearer ${user_config.owl_token}"`. This was checked with
Claude Code 2.1.337: the address and the token header both arrive as set. The
manifest check reads the same two settings and nothing else: it does not read
`OWL_URL`, `OWL_TOKEN` or any other environment variable you may have set.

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

## The skills

| Skill | What it does |
|---|---|
| `/owl:prepare` | For a repository owl already runs: reads owl's own export of the manifest (`get_manifest`), shows what owl holds that a manifest does not carry, compares it with the repository's file, and adds or updates the file through owl's pull request (`open_manifest_pull_request`, needs `write` and Admin of every application of the repository) or a local commit, with your consent. What the code suggests beyond owl's export is listed for you to decide. Otherwise: writes `.owl-manifest.yaml` from the code, validates it with owl until it is valid, shows it to you, commits it to the default branch with your consent (through a pull request where your repository works that way), imports it, and gives you the review URL. Tells you which secret values owl will generate and which you will type at approval. |
| `/owl:deploy` | Deploys a release, redeploys or stops a deployment, or rolls out a whole project environment. Shows the application, release, environment and instance first and waits for your yes. |
| `/owl:configure` | Changes an application's custom domains (and whether owl's generated address is still served) and its plain environment variables, after showing the change and getting your yes, then offers the rollout. Never a secret value: those stay on the application's Secrets tab in owl. |
| `/owl:status` | Lists applications and their running deployments, health and readiness checks, and explains what to do about a failing check. Says whether the repository's manifest still matches what owl runs. |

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

The script takes the address and the token only from the plugin's two settings.
It sends only to an `https://` address (or `http://` on this machine's own
loopback, `127.0.0.1`, `localhost` or `[::1]`), never follows a redirect,
ignores `~/.curlrc`, and skips a manifest that is a symlink (it could point at
any file). It never prints the token and passes it to `curl` in a private
temporary file, not on the command line. Without `jq` it uses
`scripts/manifest_json.py` with `python3`. Tests: `sh tests/hook-test.sh` (a
local stub of owl; needs `python3`, `curl` and `jq`).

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
| `/mcp` shows `owl` failed to connect | Check `owl_url` (no trailing slash, no `/api/mcp` at the end) and that your machine reaches owl. |
| No owl tools at all | The plugin is not enabled, or Claude Code was not restarted after install or configure. |

owl accepts only a personal API token on its MCP endpoint: a browser session is
refused (403), an anonymous call too (401). owl offers no OAuth login.

## Security

- The token is a `sensitive` setting: it is stored by Claude Code in secure
  storage (the macOS Keychain, or a user-only credentials file on Linux and
  Windows), not in settings.json. With Claude Code 2.1.337 on Linux without a
  keyring we saw it in `.credentials.json` in Claude Code's configuration
  directory.
- Never commit the token or put it in a project's `.mcp.json`. This plugin's
  `.mcp.json` holds only placeholders.
- The token acts as you, cut to its scopes. Every tool call is audited in owl.
  Give it only the scopes you need and a short lifetime; suspend or revoke it in
  owl when you no longer need it.
- No secret value passes through Claude. The manifest holds only secret
  NAMES. You type secret values in owl when you approve the proposals, and owl
  can generate some values itself. No owl tool returns a secret value.
- owl refuses a manifest that contains anything that looks like a credential,
  without quoting it back.

## Privacy

The plugin sends data only to the owl address you configure: the MCP tool
calls Claude makes, and the text of `.owl-manifest.yaml` after each edit (the
manifest check). It sends nothing to the plugin's authors or to anyone else. It
stores only its two settings (`owl_url` and `owl_token`), inside Claude Code.
What owl does with the calls is up to the owl installation you use; owl audits
every tool call made with your token.

## Trademarks

Claude and Claude Code are trademarks of Anthropic, PBC. This plugin is made by
expertni-sluzby and is not made, endorsed or supported by Anthropic.

## License

MIT — see [`LICENSE`](LICENSE).
