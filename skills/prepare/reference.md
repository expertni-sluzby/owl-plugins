# Writing `.owl-manifest.yaml`: the field reference

This page supports the `prepare` skill. It explains each field of owl's project
manifest, format version 1. The source of truth is the JSON Schema that owl
serves: call the MCP tool `get_manifest_schema`, or open
`GET <owl>/api/manifest/schema/v1` (no login needed). If this page and the
schema disagree, the schema wins. Never add a field the schema does not have:
every object in the schema refuses unknown fields.

## What the file is

The manifest describes a project as **intent**: its applications, each one's own
database, the services they use, the NAMES of their secrets, plain env,
resources, scheduled jobs, the stack and how they release. owl reads it from the
repository's **default branch** and turns it into onboarding proposals. A person
reviews and approves each proposal in owl. Nothing is applied by the file alone.

The file holds **nothing of an owl installation** and **no secret value**:

- no domain, hostname, custom domain or issuer name;
- no namespace, ArgoCD project, registry, image name or owl address;
- no ids of any kind;
- no password, token, key, connection string with credentials or private key.

owl decides these itself when it imports the file (the environment, the
namespace, the registry, the webhook token, the operators it needs).

## When owl already runs the repository

A project owl already runs may have no manifest in its repository: it was
onboarded before the manifest existed, or configured by hand in owl. owl can
then write the file itself from its own configuration. The MCP tool
`get_manifest` returns that file for the repository of one application (one
repository is one manifest, so it covers every application of the repository),
the notes on what owl holds that a manifest does not carry, and how the file on
the default branch compares with it (`repositoryFile.state`: `ABSENT`, `SAME`,
`DIFFERENT`, `INVALID` or `UNKNOWN`). The `prepare` skill starts from this file
instead of writing one from the code (its Step 0). `open_manifest_pull_request`
makes owl open the pull request that adds or updates the file. An owl older
than these tools (releases up to 2026-12-07) has neither; the file is then
written from the code, as described on this page.

The export follows the same rules as a hand-written file: secret NAMES only,
nothing of the owl installation. Change it only where the user decides to. A
changed file goes through `validate_manifest` and `import_manifest` like any
other, and for a repository owl runs the import is a change review: owl
proposes only what the file changes.

## How owl reads the file (the parser's rules)

owl reads the file as untrusted input. It refuses:

- a file over 64 KiB, an empty file, or more than one YAML document (`---`);
- nesting deeper than 16 levels;
- any YAML anchor or alias (`&name`, `*name`, `<<: *name`);
- any explicit tag (`!something`, `!!binary`, `!!set`);
- duplicate keys and complex keys;
- **any string that looks like a credential**, anywhere, even in a comment-like
  field that does not exist: a PEM block or private key, a URL with a password in
  it (`scheme://user:password@host`), known token shapes (GitHub, GitLab, Slack,
  Stripe, AWS, Google, OpenAI/Anthropic, JWT) and long high-entropy strings. The
  error names the field and never repeats the value. If this happens, the value
  is already in your working tree: remove it, and if it was ever committed, tell
  the user to rotate it.

Scalars follow **YAML 1.2**: `yes`, `no`, `on`, `off` are strings, not booleans;
a date is a string; `0x1F` is a string. Still, quote any env value that looks
like a number or a boolean, because env values must be strings.

Each error owl reports has a JSON Pointer `path` (for example
`/spec/apps/0/port`; an empty path means the whole file), a `line` where it has
one, and an English `message` that says what is allowed.

## The top level

```yaml
apiVersion: owl.letco.ai/v1
kind: Project
metadata:
  name: shop
spec:
  apps: [...]
  services: [...]     # optional
  stack: {...}        # optional
  release: {...}      # optional in the schema, but needed for a build: see below
```

- `apiVersion`: exactly one value is allowed, `owl.letco.ai/v1` for format
  version 1. Confirm it from the schema: it is `properties.apiVersion.const`
  in the result of `get_manifest_schema`. Another
  value stops the check with one error ("a newer owl wrote it").
- `kind`: always `Project`.
- `metadata.name`: the project's name, usually the repository's. Lowercase
  letters, digits and `-`, starting with a letter or digit, at most 100
  characters. owl names the services it provisions `<name>-<service>`.

## `spec.apps[]` (1 to 50, one container image each)

| Field | Required | Rule and meaning |
|---|---|---|
| `name` | yes | owl's application name. Names are global in an owl installation: use the full name (`shop-api`, not `api`). Same pattern as `metadata.name`. Unique in the file. |
| `path` | no | The app's directory, relative to the repository root. Its Dockerfile is `<path>/Dockerfile`. Default `.`. No `..`, no leading `/`. Unique in the file (one Dockerfile per directory). |
| `build.context` | no | The docker build context: the app's `path` (default) or `.`. Use `.` for a module of a build rooted higher up (a Maven reactor, a Gradle settings file, a pnpm or npm workspace). No other value is allowed. |
| `build.workflow` | no | Only for a stack member without a release of its own: the workflow file name in `.github/workflows` (ends in `.yml` or `.yaml`) that builds its image. |
| `chart` | yes | Exactly one of `path` (a chart directory in this repository, for example `helm/shop-api`) or `template: web-service` (owl's generic web-service chart). With `path`, also `pullSecrets`, `secretTargets` and `valuesFile` (see below). |
| `port` | unless `exposure: none` | The port the app listens on, 1 to 65535. With `template: web-service` and a port other than 8080, owl proposes the matching service port. |
| `exposure` | no | Who must reach the app: `internal` (default; the customer's network only), `public` (the internet: a public site, an API, a webhook receiver) or `none` (only other apps in the cluster; owl publishes no hostname). |
| `tls` | no | Which certificate, by role: `default` (default), `internal` or `public`. Never an issuer's name. Not allowed with `exposure: none` unless `default`. |
| `env` | no | Plain configuration, `NAME: "value"`, at most 100 entries, each value a string of at most 1024 characters. See "env" below. |
| `database` | no | The app's OWN database, bundled into its chart. See below. |
| `uses` | no | The services from `spec.services` this app connects to. See below. |
| `secrets` | no | The NAMES of the app's secret environment variables. See below. |
| `resources` | no | CPU and memory. See below. |
| `release` | no | Overrides `spec.release` for this app. |
| `declined` | no | Backing services the code uses that owl should deliberately NOT provide, each with a reason. See below. |
| `chartComponents` | no | Backing services the app's own chart already runs. See below. |
| `cronJobs` | no | Scheduled jobs in the app's own image. See below. |

### `env`

- Names: letters, digits and `_`, not starting with a digit.
- Values are strings: write `"8080"`, `"true"`, not `8080`, `true`.
- owl placeholders such as `{{DOMAIN}}` are allowed in a value.
- **A secret-looking name is refused here.** owl splits the name at `_` and
  refuses it in `env` when a part is one of `PASSWORD`, `PASSWD`, `PWD`,
  `SECRET`, `SECRETS`, `TOKEN`, `KEY`, `KEYS`, `APIKEY`, `CREDENTIAL`,
  `CREDENTIALS`. Put such a name in `secrets` (for example `JWT_SECRET`,
  `API_KEY`, `SMTP_PASSWORD`).
- A value of the form `$(OTHER_VAR)` is refused here; to build a variable from a
  service's connection, use `uses[].env`.
- Do not put installation facts here (an owl URL, a public hostname). If the app
  needs its own public address, use `{{DOMAIN}}`.

### `database` (the app's own database)

A database only this app uses, rendered into the app's own chart. A database
several apps share is a `service` instead.

A bundled database needs BOTH owl's database templates in the app's chart at
the commit a release is built from AND owl injecting the database values. A
release tagged on a commit whose chart lacks the templates renders the old
chart and silently skips the database. owl's `template: web-service` chart
always ships them. A chart of your own (`chart.path`) needs owl's database
files added to it (owl's chart scaffold adds the missing files, never
overwriting existing ones); without them owl may decline the database
proposal. Tell the user when an app with `chart.path` declares a `database`.

| Field | Rule |
|---|---|
| `engine` | `postgres` (a CloudNativePG cluster; the cluster needs the CloudNativePG operator) or `mssql`. |
| `env` | The variable the code reads the connection from, exactly as the code reads it. Default: `DATABASE_URL` (postgres `uri`), `ConnectionStrings__Default` (postgres `keyword`, and mssql), `SPRING_DATASOURCE_URL` (postgres `jdbc`). |
| `format` | PostgreSQL only: `uri` (pgx, lib/pq, node-pg, psycopg; default), `keyword` (Npgsql/.NET) or `jdbc` (a JDBC driver). |
| `name` | The database name, 1 to 63 letters, digits or `_`. Default: the app's name. `postgres`, `template0` and `template1` are reserved. |
| `storage` | Volume size: a whole number of `Mi`, `Gi` or `Ti` (for example `5Gi`). Default `8Gi`. |

### `spec.services[]` (0 to 50)

Backing services: caches, brokers, shared databases, search, object storage.

| Field | Rule |
|---|---|
| `name` | A short name used inside this file (what `uses[].service` refers to): lowercase letters, digits and `-`, starting with a letter, not ending with `-`, at most 30 characters. |
| `engine` | `mssql`, `mysql`, `redis`, `rabbitmq`, `postgres`, `kafka`, `elasticsearch`, `nats`, `garage` (S3-compatible object storage), `clamav` (ClamAV's clamd for virus scanning; owl 1.0.76 or later) or `mailpit` (Mailpit, a mail catcher for a test environment; owl 1.0.85 or later). |
| `placement` | `provisioned` (default: owl runs it outside the app charts; shareable), `bundled` (inside one app's chart) or `external` (runs outside the cluster; the reviewer types its address and credentials at approval). |
| `bundledIn` | Only with `placement: bundled`: the app whose chart carries it. It must use the service. Required when several apps use it. |
| `storage` | Volume size, as for `database.storage`. Not for `external`. |
| `replicas` | `1` or `3`, only for `rabbitmq`, `kafka`, `postgres`, `mysql` and `elasticsearch`. Not for `external`. |
| `database` | `postgres` and `mysql` only: the database name the apps use. Default `app`. 1 to 63 letters, digits or `_`, not starting with a digit. Fixed once provisioned. |
| `exposure` | `none` (default) or `public`, only for `engine: garage` with `placement: provisioned` (owl 1.0.86 or later): owl serves the S3 API of that Garage over HTTPS on its own host. Use it only when the code hands presigned links to people outside the cluster (an e-mail, a browser). |

Rules owl checks:

- Every service must be used by at least one app.
- `placement: bundled` works today only for `redis` and `rabbitmq`. For other
  engines owl reports it as a gap (nothing is proposed for it). A bundled service
  runs one node, so `replicas: 3` on a bundled service is a gap too.
- An S3 store the code needs: use `engine: garage` (owl provisions one) or
  `placement: external` for a store outside the cluster.
- A `clamav` service has no authentication: its `uses` entry injects only
  `<PREFIX>_HOST`, `_PORT` and `_URL` (`tcp://host:3310`), and `uses[].env`
  takes only those three sources. `storage` is refused (the signatures live on
  an emptyDir and download again at every start). An external clamd is an
  address (`tcp://host[:3310]`), never a user or password. owl lets only the
  pods of the apps that use it reach clamd.
- A Garage with `exposure: public` (owl 1.0.86 or later): owl renders an
  Ingress for its S3 port only, on `s3-<instance>.<base domain>` with a
  certificate of the environment's issuer, after a super-admin approves the
  card. Every app that uses it gets `<PREFIX>_PUBLIC_ENDPOINT`
  (`https://<host>`, no credential) from its next deploy, once the host is
  served; `uses[].env` cannot map it, so the code (or its chart) reads it by
  the prefix, and an app's own `env` entry of that name is refused. The code
  keeps reading and writing through `<PREFIX>_ENDPOINT` inside the cluster and
  signs only the links for people with the public address. Tell the user the
  risk owl documents: the Garage's key, if it leaks, works from the internet;
  a presigned link opens for anyone who holds it until it expires, and its
  signature lands in the access log of the Ingress. Never propose it from the
  code alone: ask first.
- A `mailpit` service is for a test environment only: it delivers no mail.
  owl never proposes it from the code; add it only when the user asks to
  catch the e-mails of a test environment. It has no authentication: its
  `uses` entry injects only `<PREFIX>_HOST`, `_PORT` (SMTP, 1025) and `_URL`
  (`smtp://host:1025`), and `uses[].env` takes only those three sources (no
  `USERNAME`, `PASSWORD` or web port); map the names the mailer reads, for
  example `SMTP_HOST: HOST` and `SMTP_PORT: PORT`. The mailer talks plain
  SMTP, without TLS and without a login. owl lets only the pods of the apps
  that use it reach its SMTP port, never its web UI: a person reads the mail
  through a temporary access (the `database-access` skill). `storage` is the
  volume of the caught messages (default `1Gi`); it keeps at most 1000
  messages by default and deletes the oldest beyond that, keeps them when the
  service is stopped, and does not back them up. An external Mailpit is an
  address (`smtp://host[:1025]`), but owl opens no access to its web UI. It is
  never a `declined` engine or a `chartComponents` engine.

### `uses[]` (on an app, at most 20)

| Field | Rule |
|---|---|
| `service` | A name from `spec.services`. Each service once per app. |
| `prefix` | The prefix of the injected variables, UPPER_SNAKE, starting with a letter, at most 60 characters. owl injects `<PREFIX>_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`, `_URL`, plus the engine's extras (for example `_DATABASE` for postgres and mysql). Pick the prefix the code already reads. Default: the service's name in UPPER_SNAKE; for a bundled service the engine's (`REDIS`, `RABBITMQ`). |
| `env` | Extra variables under the code's OWN names, each set from one part of the connection: `APP_VARIABLE: SOURCE`. SOURCE is `HOST`, `PORT`, `USERNAME`, `PASSWORD`, `URL`, an engine extra such as `DATABASE`, or for postgres, mysql and mssql `JDBC_URL` (credentials inside) or `JDBC_URL_NO_CREDENTIALS` (map the user and password separately from `USERNAME` and `PASSWORD`). At most 20. If owl refuses a source, its error lists the ones allowed for that engine. |

Example: a Spring app that reads `SPRING_DATASOURCE_URL`,
`SPRING_DATASOURCE_USERNAME` and `SPRING_DATASOURCE_PASSWORD` from a provisioned
PostgreSQL:

```yaml
uses:
  - service: db
    prefix: DB
    env:
      SPRING_DATASOURCE_URL: JDBC_URL_NO_CREDENTIALS
      SPRING_DATASOURCE_USERNAME: USERNAME
      SPRING_DATASOURCE_PASSWORD: PASSWORD
```

**One variable, one source.** In one app, these names must not collide: `env`
keys, `secrets` names, the database's variable (explicit or default), every
`<PREFIX>_*` name a `uses` entry injects, and every `uses[].env` name. Two
services with the same prefix collide too.

### `secrets[]` (on an app, at most 100)

| Field | Rule |
|---|---|
| `name` | The variable's name, exactly as the code reads it. |
| `description` | What the value is and how to get it (its format, a generator command, who issues it), at most 160 characters. Shown to the person who types the value. Never the value itself, and never a sample value that looks real. |
| `required` | Whether the app needs a value to work. Default `true`. Use `false` for optional integrations. |
| `generate` | **owl 1.0.48 or later:** `{ format: base64 \| hex \| alphanumeric \| uuid, length: 16..128 }`. `base64` and `hex` count `length` in BYTES (default 32), `alphanumeric` in CHARACTERS (default 32), `uuid` takes no `length`. owl generates the value at approval and never shows it. Omit it and a person types the value at approval. |

**Which secrets owl may generate.** An owl older than 1.0.48 refuses the
unknown field. If `validate_manifest` refuses it, drop `generate`, move the
secret to the typed ones and tell the user they will type its value.

- Generate only values **the app itself owns** and whose format is known or free:
  signing keys, encryption keys, session or cookie secrets, an internal password
  between the app's own parts. Read the code for the format: a key that must be
  32 random bytes in base64, a hex key of a given length, a UUID.
- **Never generate third-party credentials**: API keys of an outside service,
  OAuth client ids and secrets, SMTP, S3 or payment credentials, the webhook
  secret an outside service issues. Those come from the outside service, so a
  person types them.
- If the code documents a format owl cannot express (for example a PEM key pair,
  or a key of exactly 7 characters), leave the secret typed and write the format
  in `description`.

Do not declare as a secret what owl injects itself: the database connection of
`database`, and the `<PREFIX>_*` variables of `uses`.

### `resources` (on an app, and on each cron job)

| Field | Rule |
|---|---|
| `cpu` | CPU request, required: `250m`, `0.5`, `1`. |
| `memory` | Memory request, required: `256Mi`, `1Gi`. |
| `memoryLimit` | Memory limit, at least the request. Default `512Mi`, so **a memory request above 512Mi needs a `memoryLimit`**. |
| `cpuLimit` | CPU limit, at least the request. Default none. |

Values are Kubernetes quantities (a string like `"250m"` or a number like
`0.5`). owl refuses a real deploy without resources, so declare them. Size them
from what the app is (a small Node or Go API: `cpu: 100m`, `memory: 128Mi`; a
JVM app: `memory: 512Mi` or more with a `memoryLimit`), and tell the user these
are estimates.

### `release` (on `spec`, or per app)

The schema marks it optional, but **without a `release` block (on the app or
on `spec`) owl proposes no build or release workflow**, so nothing builds the
app's image. Write `release: {trigger: tag}` (as `spec.release` for all apps)
unless the user declines. If the repository already holds owl's workflows the
block does no harm: owl compares the files and keeps identical ones.

If the repository's own CI builds the images and should keep doing it (for
example it builds a target of a multi-stage Dockerfile, builds several images,
or deploys only some releases), write `release: {trigger: webhook}` instead,
after the user confirms. owl then proposes no build or release workflow. The
CI must report each built image to owl's release webhook
(`POST /api/v2/webhooks/release`, the application's webhook token from its
Webhook tab in owl) and a failed build to `POST /api/v2/webhooks/build-failed`.
owl's readiness list then shows whether a release has arrived and whether its
image is in owl's Harbor. `webhook` needs owl 1.0.71 or later: if
`validate_manifest` refuses it, leave the `release` block out and tell the user
that owl will not know about the CI's releases until owl is upgraded.

| Field | Rule |
|---|---|
| `trigger` | `tag` (default): publishing a GitHub release builds the image with owl's workflow and owl deploys it. `webhook`: the repository's own CI builds the image and reports each release to owl's release webhook; owl proposes no workflow. |
| `previews` | `true` = every pull request gets its own preview deployment. Default `false`. Not allowed with `trigger: webhook`. |
| `previewTtlHours` | 1 to 720, only with `previews: true`. Default 24. |

### `stack`

Apps deployed together as one rollout:

```yaml
stack:
  name: shop
  members: [shop-api, shop-web]
```

`members` must be declared app names, each once. A member without a release
needs `build.workflow`, else owl reports a gap.

### `declined[]` (on an app, at most 10)

The answer to owl's service-coverage check, so an import does not ask again:
the code uses a service, but owl should not provide it. Each entry has
`engine` (`postgres`, `mysql`, `mssql`, `redis`, `rabbitmq`, `kafka`,
`elasticsearch`, `nats`, `clamav`) and `reason` (1 to 300 characters, never a secret, for
example "Only the integration tests use Kafka."). One entry per engine. Never an
engine the same app is given (its own database, a service it uses, a chart
component). Ask the user before you decline anything: it is their decision.

### `chartComponents[]` (on an app, at most 20)

Services the app's OWN chart already deploys (a database subchart, its own
StatefulSet). owl records them and manages nothing of them. Each entry:

| Field | Rule |
|---|---|
| `engine` or `label` | Exactly one. `engine` as in `declined` (it then covers that engine's need); `label` is free text for anything else (for example `MongoDB`, `MinIO`), 1 to 40 characters. |
| `service` | The Kubernetes Service name the chart renders, with `{{INSTANCE}}` for the Helm release name, for example `"{{INSTANCE}}-postgresql"`. Quote it (it starts with `{`). At most 63 characters, `{{INSTANCE}}` counted as 20, used at most once. |
| `port` | The Service port the app connects to. |

Read the chart (`Chart.yaml` dependencies, the `charts/` folder, the templates)
to find the Service name. Never both decline and record the same engine.

### `chart.pullSecrets[]` (only with `chart.path`, at most 8)

Further namespaces the app's OWN chart runs pods in that pull the app's images
from owl's Harbor (for example a `<release namespace>-builds` namespace the
chart creates). owl seals the credential of a PULL-ONLY robot of the app's
Harbor project for each of them at every deploy and puts the sealed
`.dockerconfigjson` at `valuesPath`; the chart renders it as a SealedSecret of
type `kubernetes.io/dockerconfigjson` named `name` in that namespace. owl's own
pull secret (`regcred`) covers only the release namespace. Needs owl 1.0.74 or
later: if `validate_manifest` refuses the field (an older owl), leave it out and
tell the user that those pods need a pull secret set up by hand.

| Field | Rule |
|---|---|
| `namespaceSuffix` | The namespace is `<release namespace>-<suffix>`. 1 to 20 lowercase letters, digits or `-`, starting and ending with a letter or digit. |
| `name` | The Secret name the chart's pods pull with (`imagePullSecrets`). A lowercase Kubernetes name, at most 63 characters; once per namespace. |
| `valuesPath` | Where in the chart's values the sealed `.dockerconfigjson` goes, for example `builds.pullSecret.sealedValue`. 1 to 6 dot-separated keys, at most 200 characters. Never under a key owl writes itself (`fullnameOverride`, `image`, `imagePullSecrets`, `imageCredentials`, `ingress`, `owl`, `appSecrets`, `boundServices`, `global`), and never equal to, inside or around another entry's path. |

Read the chart's templates for objects with a `namespace:` other than the
release's and for `Namespace` objects, and for the values key the chart reads
the sealed pull secret from. Declare only namespaces the chart actually renders
pods in with the current values: owl seals for every entry at every deploy.

### `chart.secretTargets[]` (only with `chart.path`, at most 16)

Secrets the app's OWN chart renders from the app's secrets, one per component
that must hold only its own keys (for example an `admin-api` and an
`orchestrator` Secret). Without targets owl seals every secret of the app into
ONE Secret (`<instance>-secrets`) and sets it at `appSecrets` and the Secrets
tab's Helm values path; a chart that does not read those gets nothing. With
targets owl seals, at every deploy, each key whose secret holds a value in owl
for the target's namespace and Secret name (scope strict) and merges the
ciphertexts KEY BY KEY into the map at `valuesPath`: keys the repository sealed
into that map itself stay, and owl's key replaces a same-named one. A key owl
holds no value for is left to the chart's values. A secret any target names
goes only to its targets. Needs owl 1.0.80 or later: if `validate_manifest`
refuses the field, leave it out and tell the user.

| Field | Rule |
|---|---|
| `namespaceSuffix` | Optional. Leave it out for the release namespace; set, the namespace is `<release namespace>-<suffix>` (1 to 20 lowercase letters, digits or `-`). |
| `name` | The Secret the chart's SealedSecret creates there. A lowercase Kubernetes name, at most 63 characters; once per namespace; never a pull secret's, never `regcred`, never a Secret owl renders itself in the release namespace (the deploy refuses those). |
| `valuesPath` | Where the chart reads the map of key to sealed value, for example `sealedSecrets.adminApi`. The same rules as `pullSecrets[].valuesPath`; the value there must be a map (or absent), or the deploy fails. |
| `keys` | 1 to 100 entries, each `key` (the data key in the Secret) and optionally `secret` (the app secret whose value it carries; default the secret named like the key). Every carried secret must be declared in the app's `secrets`. One secret may feed several keys and targets. |

Read the chart's templates for SealedSecrets it renders from its values and
the values key each one reads. The chart must render a map of key to
ciphertext as `encryptedData`; offer that change if it reads another shape.
Prefer a `valuesPath` of its own (for example `owlSecrets.adminApi`) that the
chart merges over the values the repository seals, to merging into a map the
repository keeps: a map of names like `CLIENT_SECRET` to long ciphertexts in a
committed values file reads as a secret to scanners such as Gitleaks and
Semgrep, and owl's map exists only in the deployed values.
Declare the secrets as usual in `secrets`: `required: false` for a key the
repository already seals (a value typed in owl then overrides it).

A pod reads a Secret through `envFrom` or `secretKeyRef` only when it starts,
so a value changed in owl must roll the pods that read it. From owl 1.0.83
owl writes, at every deploy, a revision per Secret at `owl.secretRevisions`
(key: the target's `valuesPath`, or `appSecrets` for the application Secret)
that changes exactly when the values owl holds for it change. Offer to put it
into a pod annotation of each component that reads the Secret, for example
`checksum/owl-secrets: {{ index ((.Values.owl | default dict).secretRevisions | default dict) "owlSecrets.adminApi" | default "" }}`.
Never a checksum of owl's ciphertext: owl seals again at every deploy, so it
would roll the pods at every deploy. owl's readiness row says when the chart's
templates never mention `secretRevisions`.

### `chart.valuesFile` (only with `chart.path`)

A YAML file in the repository that holds the app's values. At every deploy
owl reads it at the release's commit (the same repository and commit Argo CD
takes the chart from) as the BASE, merges the template on owl's Chart tab on
top of it as an OVERRIDE, fills in the placeholders (`{{DOMAIN}}`,
`{{NAMESPACE}}`, `{{IMAGE_TAG}}` and the others owl knows) and uses the result.
The merge is that of two Helm `-f` files: maps merge, a value or list of the
override replaces the file's, `key: null` in the override removes the file's
key, and an empty override means exactly the file. Nobody copies the file into
owl, and owl never changes it.

When the values file is first set, owl moves the template its Chart tab held
aside (shown there to copy from) and the override starts empty, so the next
deploy renders exactly the file. The Chart tab, `set_environment_variables`
and owl's onboarding cards then write the override. A file owl cannot read or
use (missing at that commit, more than 100,000 characters, not a YAML map,
empty) fails the deploy before Argo CD syncs anything; owl never falls back to
the override alone. Needs owl 1.0.77 or later (owl 1.0.77 deployed the file
alone and refused edits of the Chart tab's template; 1.0.78 adds the
override): if `validate_manifest` refuses the field, leave it out and tell the
user the template is kept on the Chart tab.

The value is a path relative to the repository root, for example
`helm/shop/values-prod.yaml`: names separated by `/`, no `..`, no leading `/`,
ending in `.yaml` or `.yml`, at most 200 characters. Use it when the
repository already holds such a file, or when the user wants the deployment's
values reviewed in pull requests. The file never holds a secret value (only
sealed values, which are ciphertext).

### `cronJobs[]` (on an app, at most 20)

Scheduled jobs that run the app's OWN image with its env. They render only with
owl's `web-service` chart or a chart scaffolded from it.

| Field | Rule |
|---|---|
| `name` | 1 to 30 lowercase letters, digits or `-`, starting and ending with a letter or digit. Unique in the app. |
| `schedule` | Five cron fields (`"0 3 * * *"`) or `@hourly`, `@daily`, `@midnight`, `@weekly`, `@monthly`, `@yearly`, `@annually`. **Quote it**: a value that starts with `*` or `@` is not plain YAML. No `TZ=` prefix. |
| `timeZone` | Optional IANA name (`Europe/Prague`, `UTC`). Default: the cluster's. |
| `command` | The command, one list element per argument (`[node, scripts/report.js]`). Replaces the image's entrypoint. |
| `args` | Arguments, one element per argument. A job needs `command` or `args` (or both). |
| `concurrencyPolicy` | `forbid` (default), `allow` or `replace`. |
| `resources` | **Required**, sized for the job, same rules as an app's. |

No secrets in `command` or `args`: a job reads the app's secrets from its env.

## What the manifest cannot say (on purpose)

The environment and its domain, a custom domain, an issuer name, an existing
namespace, the ArgoCD project, the registry and its robot accounts, owl's
address, Tailscale exposure, sidecars, secret values and any id. If the project
needs one of these, tell the user it is set in owl after the import.

## A realistic example

A monorepo with a public API (Node) that has a nightly job, an internal admin
web app with its own chart, a shared provisioned PostgreSQL and Redis.

```yaml
apiVersion: owl.letco.ai/v1
kind: Project
metadata:
  name: shop
spec:
  apps:
    - name: shop-api
      path: services/api
      chart:
        template: web-service
      port: 3000
      exposure: public
      env:
        LOG_LEVEL: info
        NODE_ENV: production
        PUBLIC_BASE_URL: "https://{{DOMAIN}}"
      uses:
        - service: db
          prefix: DB
          env:
            DATABASE_URL: URL
        - service: cache
          prefix: REDIS
      secrets:
        - name: SESSION_SECRET
          description: Signs session cookies; 48 random bytes, base64-encoded.
          generate:
            format: base64
            length: 48
        - name: STRIPE_API_KEY
          description: Stripe secret key (Dashboard > Developers > API keys).
        - name: SENTRY_DSN
          description: Sentry project DSN; leave empty to disable error reporting.
          required: false
      resources:
        cpu: 100m
        memory: 256Mi
        memoryLimit: 512Mi
      cronJobs:
        - name: nightly-report
          schedule: "0 3 * * *"
          timeZone: Europe/Prague
          command: [node, scripts/report.js]
          resources:
            cpu: 50m
            memory: 128Mi
            memoryLimit: 256Mi
    - name: shop-admin
      path: services/admin
      chart:
        path: services/admin/helm
      port: 8080
      exposure: internal
      uses:
        - service: db
          prefix: DB
      resources:
        cpu: 100m
        memory: 128Mi
  services:
    - name: db
      engine: postgres
      database: shop
      storage: 10Gi
    - name: cache
      engine: redis
  release:
    trigger: tag
    previews: true
    previewTtlHours: 48
```

Remove the `generate` block if the target owl does not know that field yet
(`validate_manifest` then reports it as an unknown field), and tell the user
they will type `SESSION_SECRET` at approval.

An editor can validate the file while you type with a first-line comment
`# yaml-language-server: $schema=<owl>/api/manifest/schema/v1`. Never commit
that comment with an address in it: the file must work with any owl.

## Pitfalls owl refuses (check these before you validate)

1. An unknown field anywhere (every object has a closed set of fields). A typo
   like `ports:` or `replica:` is an error that lists the allowed fields.
2. `port` missing on an app whose `exposure` is not `none`.
3. `tls: internal` or `tls: public` with `exposure: none`.
4. `chart` with both `path` and `template`, or with neither; `pullSecrets` or
   `secretTargets` with `template`; a `secretTargets` key carrying a secret the
   app's `secrets` does not declare.
5. `build.context` other than the app's `path` or `.`.
6. Two apps with the same `name` or the same `path`.
7. A number or boolean as an `env` value (write `"3000"`, `"true"`).
8. A secret-looking name (`..._PASSWORD`, `..._TOKEN`, `..._KEY`, `..._SECRET`)
   in `env` instead of `secrets`.
9. Two sources for one variable: an `env` key that is also a secret name, a
   `uses` prefix whose `<PREFIX>_URL` equals an `env` key, two services with the
   same prefix, a secret named like the database's variable.
10. A memory request above 512Mi without `memoryLimit`, or a limit below its
    request.
11. `previewTtlHours` without `previews: true`.
12. A service no app uses; `bundledIn` without `placement: bundled`, or naming an
    app that does not use the service; `storage` or `replicas` on an external
    service; `replicas` on an engine other than rabbitmq, kafka, postgres, mysql
    and elasticsearch; `database` on an engine
    other than postgres or mysql.
13. A `uses[].env` source the engine does not have (for example `JDBC_URL` on
    redis).
14. A stack member that is not a declared app.
15. A `declined` engine the same app also gets (its database, a service it uses,
    a chart component), or two `declined` entries for one engine.
16. An unquoted cron `schedule` starting with `*` or `@`, a `TZ=` prefix in it,
    a job with neither `command` nor `args`, or a job without `resources`.
17. YAML anchors, aliases, tags, or several documents in one file.
18. Anything that looks like a credential, anywhere in the file.
