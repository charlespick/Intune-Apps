# Intune-Apps

Recipes for packaging Windows apps as Intune Win32 apps with
[Yardstick](https://github.com/jeffpearson1/Yardstick), and macOS apps with
[AutoPkg](#macos-apps). Each recipe finds the latest release, downloads it,
checks it and builds the Intune package, so you can drop them into your own
setup.

Most are developer and admin tools (cloud CLIs, Kubernetes tools, Git and its
clients, editors, runtimes, RSAT), with ARM64 variants where the vendor ships
an ARM64 build. See [`Recipes/`](Recipes/) for the full list.

## What's different about these recipes

- **Verified downloads.** Recipes check each download's Authenticode signature
  against the publisher's name, its SHA-256 against the one the publisher or the
  GitHub API lists, or both. The exception is OpenRGB, which is unsigned and
  publishes no checksum, so only its size and version are checked.
- **Latest release from the source.** Versions come from the vendor's API or
  release feed, not from scraping a download page where an API exists.
- **Version-tolerant detection.** Where a recipe's detection compares versions,
  it accepts the packaged version *or newer*, so a self-updating app isn't flagged
  as missing after it updates itself.
- **ARM64 variants.** `<App>.arm64.yaml` uses `base: <App>` and overrides only
  the download, `id`, `displayName` and `architecture`.
- **No site-specific settings.** No scope tags, groups or owners. Set those in
  your own `preferences.yaml` or in Intune.

Each recipe starts with a comment saying what it packages and how. Recipes based
on one of the engine's own recipes say which one and what changed.

### Single-executable tools

CLIs that ship as one executable (kubectl, Helm, Terraform, step and others)
don't have an installer. Their recipes use two scripts from
[`Scripts/Packaged/`](Scripts/Packaged/):

- `Save-PackagedTool.ps1` runs at packaging time. It downloads the release,
  verifies it, pulls the executable out of the archive and builds the package.
- `Invoke-PackagedTool.ps1` runs on the device as SYSTEM. It installs the tool to
  `C:\Program Files\Makerland Packaged\<name>` and puts that folder first on the
  system PATH. Uninstall reverses both.

Detection runs the tool's own version command, so it checks the tool really runs,
not just that a file exists.

## Using these recipes

1. Copy the recipes you want into your Yardstick `Recipes` folder. For a
   single-executable tool, also copy `Scripts/Packaged/` into your `Scripts`
   folder.
2. Add an icon for each recipe, named as its `iconFile`. Icons are vendor logos,
   so they aren't in this repo.
3. Test the install and detection on a device before you assign the app.

The recipes target the Yardstick version pinned as `ENGINE_REF` in
[`yardstick.yml`](.github/workflows/yardstick.yml), with its tag in a comment.

## macOS apps

[`MacRecipes/`](MacRecipes/) holds [AutoPkg](https://github.com/autopkg/autopkg)
recipes for Apple Silicon Macs. [`macos.yml`](.github/workflows/macos.yml) runs
them daily on a GitHub-hosted macOS runner and uploads new versions to Intune.
Pull requests run every recipe as a dry run that stops before the upload.

- **Self-contained.** Each recipe downloads, checks, packages and uploads in one
  file, with no parent recipes from other repos. They use AutoPkg's own
  processors plus a few small ones in
  [`MacRecipes/Processors/`](MacRecipes/Processors/).
- **Verified downloads.** Every recipe checks the publisher's Developer ID
  signature (pinned to its Team ID), the publisher's SHA-256, or both. GitHub
  release assets are checked against the digest the GitHub API records.
- **Everything as a package.** A vendor's signed PKG goes to Intune unchanged.
  Apps that ship in a DMG or zip are put, untouched and still signed by the
  vendor, in a package that installs them to `/Applications`, so Intune updates
  them even where they're only Available. Apps whose own
  updater runs as root, so it works without admin rights, are detected without
  a version; every other app is detected by version and kept current by Intune.
- **CLIs as packages.** Tools that ship as a bare executable or archive are
  built into a package that installs them to `/usr/local/bin`. The Azure CLI and
  the Google Cloud CLI ship as their vendors' archives with no Python, so each
  gets its own [python-build-standalone](https://github.com/astral-sh/python-build-standalone)
  build at the version the vendor's launcher or installer expects.
- **Pinned tooling.** AutoPkg is pinned to an exact version, and the extra
  Python packages are hash-locked in `MacRecipes/requirements.txt`.

Each recipe first works out the version it would upload, from the vendor's
feed or API, and `IntuneVersionGate.py` stops it there if Intune already has
that version, so a day with no releases downloads almost nothing. The few
apps whose vendors publish no version before download are always rebuilt; the
uploader still skips them when Intune is current. A manual run with `force`
rebuilds everything.

`IntuneAppUploader.py` and its `IntuneUploaderLib/` are a fork of
[intune-uploader](https://github.com/almenscorner/intune-uploader) by Tobias
Almén (Apache License 2.0). It signs in by exchanging the job's GitHub OIDC token
for a Microsoft Graph token, the same workload identity federation the Windows
workflow uses, instead of a client secret. It also compares versions
numerically, assigns existing Intune categories by name without creating any,
skips a missing icon, and checks every step of the upload to Azure storage,
fetching a fresh upload URL when storage refuses one. The file headers list
every change from upstream.

To use these recipes, put the `MacRecipes/` folder in your `RECIPE_SEARCH_DIRS`,
and set `ICONS_DIR`, `TENANT_ID` and `CLIENT_ID` in your AutoPkg preferences.
Recipes for apps that need settings to be useful, such as the Cloudflare One
Client, say so in their header; deliver those settings with a configuration
profile.

## My own deployment

I deploy every recipe here to my personal Intune tenant, straight from GitHub
Actions, so I don't accept pull requests. Fork the repo or copy the recipes you
want instead.

## License

[MIT](LICENSE).
