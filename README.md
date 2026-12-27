# InterfaceLayer

The marketplace for my Claude Code plugins.

```text
/plugin marketplace add jagp/interface-layer
/plugin install <plugin>@interface-layer
```

## Plugins

| Plugin | Version | Repo |
|---|---|---|
| cc-gitflow-regulator | 1.4.0 | [jagp/cc-gitflow-regulator](https://github.com/jagp/cc-gitflow-regulator) |
| claude-tui-dashboard | 1.1.0 | [jagp/claude-tui-dashboard](https://github.com/jagp/claude-tui-dashboard) |
| knowledge-hub | 0.1.1 | [jagp/knowledge-hub](https://github.com/jagp/knowledge-hub) |
| omnilog | 1.1.0 | [jagp/omnilog](https://github.com/jagp/omnilog) |
| truename | 0.0.2 | [jagp/truename](https://github.com/jagp/truename) |
| xray-mod | 2.0.0 | [jagp/xray-mod](https://github.com/jagp/xray-mod) |

## How the catalog works

This repo holds no plugin code. `.claude-plugin/marketplace.json` lists each plugin
and where to fetch it. Each plugin is developed and released in its own repo.

Every entry is pinned to a **release commit**: `ref` names the release tag, and `sha`
is the commit that tag pointed to when the entry was written. Claude Code installs
that exact commit, so later work on a plugin's `main` doesn't reach anyone until
the entry here is updated. This repo has only `main`: it is a catalog, not code.

Plugins whose own repo has no release yet aren't listed.

## The release pipeline

Once a release is decided, nothing after it needs a human. `/finish-release` in a
plugin's repo opens the release PR and starts `.github/workflows/pipeline.yml`
(see [Setup](#setup)). The run waits for the PR's checks, looks every 20 seconds, and
gives up after 45 minutes. It also runs on a schedule as a fallback, but GitHub runs
that only a few times a day. You can start it from the Actions tab too (optionally for
one plugin, or as a dry run). For each plugin listed here, whether it is a whole repo
or a subfolder of one, it does five things:

1. **Merges "move" PRs once their checks pass.** These are `release/X.Y.Z` or
   `hotfix/X.Y.Z` into `main`, and `main` back into `develop` or an open
   `release/*`. Every check on the PR must have passed, two looks in a row, and at
   least one must exist. A release must also carry its own version in `plugin.json`
   and be newer than the last one. The merge is always a merge commit. A repo's
   releases go out one at a time, lowest version first.
2. **Finishes a landed release.** After a release PR merges into `main`, it runs
   the gitflow plugin's own `finish-release.sh`: tag `vX.Y.Z`, merge back, push,
   and publish the GitHub Release. The gitflow plugin used is the version this
   catalog pins. Tests aren't run again: the pipeline only merges once they passed,
   and merging by hand is your own go-ahead. A merge that is taken back off `main`
   before it is tagged isn't released.
3. **Bumps the pin.** It moves the entry to the newest release, but only when
   the tag is a strict `vX.Y.Z`, the tagged commit is on the plugin's `main`,
   and that commit's `plugin.json` says the same version.
4. **Merges its own bump PR.** Those checks are stricter than a click.
5. **Opens an issue here when a release is stuck**, assigned to you, saying why. It
   closes the issue once the release goes through.

What stays human: feature PRs (they add content), starting a release
(`/start-release`, `/finish-release` in the plugin's repo), new listings here,
and stuck releases. A draft release PR is left alone until it is marked ready.
Each run's summary lists every action. **For a listed plugin, don't run
`/finish-release` again to finish a release whose PR is open.** The PR's own
description says to, but that text comes from the gitflow plugin and predates this
pipeline. Finishing by hand as well would build a second merge back on a stale
`develop`. To see what the pipeline would do now:

```text
GH_TOKEN=... python .github/scripts/pipeline.py --dry-run --gitflow-dir <cc-gitflow-regulator checkout>
python .github/scripts/bump_pins.py --dry-run
```

### Testing it

The tests run whole releases with real git and the real gitflow scripts, against a
throwaway GitHub on disk (`.github/scripts/testing/`). `replay.py` puts each plugin back
to the moment before each past release, and checks that the pipeline ships the same
files with no click:

```text
GITFLOW_DIR=<cc-gitflow-regulator checkout> python -m unittest discover -s .github/scripts
python .github/scripts/testing/replay.py --gitflow-dir <cc-gitflow-regulator checkout>
```

With `--timed` it uses the real waiting times and a slow GitHub, and fails when a release
is listed two minutes or more after its tests passed. CI runs that too, and rehearses a run
against the real GitHub without changing anything.

### Setup

- **Start it from `/finish-release`.** Once per computer, with a cc-gitflow-regulator
  newer than 1.3.0 and `gh` logged in:

  ```text
  git config --global gitflow.release.prOpenedCommand "gh workflow enable pipeline.yml -R jagp/interface-layer; gh workflow run pipeline.yml -R jagp/interface-layer"
  ```

  (`enable`, because GitHub switches the workflow off after 60 days without a commit here.)
  It runs for every repo you release with that plugin. For one that isn't listed here,
  the run finds nothing to do. Without this setting, start the pipeline by hand after
  opening the release PR, or wait for the schedule.
- **Plugin CI.** Each listed plugin repo needs a CI workflow that runs its tests
  on pull requests. Without one, the pipeline never merges into that repo.
- **Token.** Create a **fine-grained token** (GitHub → Settings → Developer
  settings → Fine-grained tokens) with:
  - repository access: only the listed plugin repos
  - permissions: Contents read/write, Pull requests read/write, Workflows
    read/write, Commit statuses read

  Fine-grained tokens can't be given access to checks, so the pipeline can only see
  them in **public** plugin repos. Give the token an end date and renew it before then;
  a refused token gets an issue. Anyone who can push a branch to this repo can use the
  secret from a workflow there.

  Store it in this repo as the Actions secret **`PIPELINE_TOKEN`**. Without it,
  steps 1-2 are skipped, pin bumps still run, and an issue says so.
- **Finished release branches.** Delete a `release/*` branch left on origin after its
  release is out. The pipeline deletes the ones it finishes. gitflow takes a leftover
  for an open release: it refuses to start the next one, and would merge a hotfix back
  there instead of into `develop` (the pipeline stops the hotfix and says so).
- **Actions settings.** Settings → Actions → General → "Allow GitHub Actions to
  create and approve pull requests".
