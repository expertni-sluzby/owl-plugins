# Changelog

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
