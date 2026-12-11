# Intune-Apps

Win32 apps for the Makerland Intune tenant, packaged and published by
[Yardstick](https://github.com/jeffpearson1/Yardstick). This repo is configuration
only: one recipe per app in `Recipes/` and `preferences.yaml`.

Icons are vendor logos, so they aren't in this repo. They live in a private Azure
blob container (`icons`, flat, named as each recipe's `iconFile`), and the publish
job downloads them with the same identity Yardstick signs in with.
The engine is checked out at the commit pinned as `ENGINE_REF` in both workflows, with its tag in a comment.

Nothing here identifies the tenant. The tenant and client IDs live in the `intune`
environment's secrets, and Yardstick signs in with the job's GitHub OIDC token
(workload identity federation), so no client secret exists.

## Workflows

| Workflow | Runs when | Does |
|---|---|---|
| `yardstick.yml` | Push to `main` touching recipes, scripts or preferences; nightly at 06:00 UTC; manually | Runs `Yardstick.ps1 -All -NoInteractive -NoEmail` in the `intune` environment and publishes to the tenant |
| `validate.yml` | Pull requests to `main` | Runs the engine's recipe schema check and checks both workflows pin the same engine tag. Touches no tenant |

- Merging to `main` publishes. A failed app turns the run red (exit 40) and is
  annotated by name.
- Yardstick skips an app whose version is already in Intune, so most nightly runs
  only check versions.
- Apps publish unassigned. Assign the first version in Intune; later versions carry
  assignments and dependencies forward.
- `displayName` is how Yardstick finds an app's earlier versions. Renaming a
  published app strands them.

## Who can publish

Anything that can get an OIDC token for `repo:<owner>/Intune-Apps:environment:intune`
can create Win32 apps that run as SYSTEM on assigned devices. That token is only
issued to jobs in the `intune` environment, which only `main` may deploy to.

- Only `yardstick.yml` uses the `intune` environment, and its job runs no
  third-party actions.
- `validate.yml` runs on `pull_request` (never `pull_request_target`) with a
  read-only token, no environment and no secrets.

## Adding an app

1. Copy a recipe from the engine's `Recipes/` at the pinned tag, or from its
   `Templates/`. The filename and `id` must match.
2. Upload the icon to the `icons` container (PNG or JPEG, at most 512x512 and
   750 KB) before merging. Uploading an icon doesn't start a run.
3. Open a PR. Validation checks the schema, not icons, and not whether the installer
   or detection works, so test the install before merging.

To park a recipe, rename it to `<id>.disabled` or move it into a `Disabled` folder.

To bump the engine, set `ENGINE_REF` to the new tag's commit SHA in both workflows in one PR.
