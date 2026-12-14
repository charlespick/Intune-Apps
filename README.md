# Intune-Apps

Recipes for packaging Windows apps as Intune Win32 apps with
[Yardstick](https://github.com/jeffpearson1/Yardstick). Each recipe finds the
latest release, downloads it, checks it and builds the Intune package, so you can
drop them into your own Yardstick setup.

Most are developer and admin tools (cloud CLIs, Kubernetes tools, Git and its
clients, editors, runtimes, RSAT), with ARM64 variants where the vendor ships
an ARM64 build. See [`Recipes/`](Recipes/) for the full list.

## What's different about these recipes

- **Verified downloads.** Recipes check every download against the publisher's
  SHA-256, from a checksum file or the GitHub API's asset digest, and check
  Authenticode signatures where the publisher signs.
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

## macOS apps (prototype)

[`MacRecipes/`](MacRecipes/) holds [AutoPkg](https://github.com/autopkg/autopkg)
recipes for macOS apps. [`macos.yml`](.github/workflows/macos.yml) runs them on a
GitHub-hosted macOS runner and uploads them to Intune with
[intune-uploader](https://github.com/almenscorner/intune-uploader).

The uploader normally signs in with a client secret or certificate.
`MacRecipes/Processors/IntuneAppUploaderWIF.py` subclasses it and replaces only the
sign-in: it exchanges the job's GitHub OIDC token for a Microsoft Graph token, the
same workload identity federation the Windows workflow uses. AutoPkg, the core
recipes and intune-uploader are pinned to exact versions, and the extra Python
packages are hash-locked in `MacRecipes/requirements.txt`.

## My own deployment

I deploy every recipe here to my personal Intune tenant, straight from GitHub
Actions, so I don't accept pull requests. Fork the repo or copy the recipes you
want instead.

## License

[MIT](LICENSE).
