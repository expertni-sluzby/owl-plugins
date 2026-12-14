# Changelog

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
