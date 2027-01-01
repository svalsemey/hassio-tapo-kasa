# Contributing

Thank you for your interest in improving Tapo / Kasa for Home Assistant.

This guide comes from
[svalsemey/hassio-harness](https://github.com/svalsemey/hassio-harness)
and is the same for all its integrations. What only concerns this one is in the
[last section](#specific-to-this-integration).

## Reporting issues

- Use the issue forms: they ask for what most issues need, such as the versions
  and the debug logs. Attach the diagnostics file when the integration has one.
- Enable debug logging from the menu of the entry, reproduce the problem, then
  disable it to download the log.
- Remove credentials and personal data from everything you attach.
- Never report a vulnerability in a public issue: see [SECURITY.md](SECURITY.md).

## Local development

Link or copy `custom_components/tapo_kasa` into the `custom_components` folder
of a Home Assistant
[development environment](https://contributors.home-assistant.io/core/development/environment/),
restart it, then add the integration from the user interface.

## Code style and quality

- The syntax of the Python version that the minimum supported Home Assistant runs
  on, which its `.python-version` file gives: `type` aliases, PEP 695 generics,
  `except A, B:`, and never `from __future__ import annotations`.
- Strong typing everywhere; every overriding method carries `@override`.
- No bare `except` and no `except Exception`; catch explicit exceptions and
  raise translated Home Assistant exceptions with `from err`.
- Docstrings for every module, class and function; comments explain why, in
  English.
- Prefer Home Assistant helpers to home-grown abstractions
  (`DataUpdateCoordinator`, entity descriptions, `icons.json`, translated
  exceptions). Validation schemas use `probatio`.
- Never log credentials nor personal data, and keep them out of the diagnostics.
- Follow the
  [quality scale](https://contributors.home-assistant.io/core/quality-scale/) of
  Home Assistant. When the integration has a `quality_scale.yaml`, update the
  status of a rule in the pull request that implements it.

## Static checks

- Ruff, with the rules of Home Assistant core, which apply when the repository is
  checked out as the `config` folder of a core checkout: `ruff check .` and
  `ruff format .`
- mypy, with the strict options of Home Assistant set in `pyproject.toml`: `mypy`
- hassfest, from the root of that core checkout:
  `python3 -m script.hassfest --integration-path config/custom_components/tapo_kasa`

## Tests

The tests run on the latest stable Home Assistant. The validation workflow also
runs them, without comparing the snapshots, on the minimum supported version
(`homeassistant` in `hacs.json`), or on 2026.11.0 when that version is older:
`pytest-homeassistant` does not exist for earlier ones.

```shell
uv venv .venv --python "$(curl -sS https://raw.githubusercontent.com/home-assistant/core/master/.python-version)"
VIRTUAL_ENV=.venv uv pip install -U -r requirements_test.txt
VIRTUAL_ENV=.venv uv pip install -r requirements_test.txt \
  -c .venv/lib/python3.*/site-packages/homeassistant/package_constraints.txt
.venv/bin/mypy
.venv/bin/pytest --cov
```

The second installation brings every package to the version Home Assistant pins.
Repeat both for a new Home Assistant release.

- Snapshots change after an intended change or a new Home Assistant release:
  regenerate them with `.venv/bin/pytest --snapshot-update` and review the diff.
- The validation fails when the coverage, branches included, falls below
  100% in total. No line nor branch of any module is left without a test.
- Never commit data from a real installation: no credentials, identifiers, names
  nor locations.

## Translations

`translations/en.json` holds the English texts, each written in full: nothing
resolves a reference (`[%key:...%]`) in a custom integration, which has no
`strings.json` either. Every change of it updates all the files of
`translations/` in the same pull request, with natural wording following the
official Home Assistant translation of each language.

## Shared files

This guide, the workflows that call those of the harness, `renovate.json`,
`pyproject.toml` and `.github/FUNDING.yml` come from the harness: change there
what every integration shares. Local additions to these files survive the
updates; those of this guide belong in its last section.

## Commit and pull request guidelines

- One feature or fix per pull request, with its tests, documentation and
  translations.
- Commit subject in the imperative mood, capitalized, without prefix nor final
  period; the body explains what changed and why.
- The `version` of `manifest.json` is raised only by a commit changing the
  behavior of the integration, or its requirements to fix a vulnerability or an
  incompatibility; its release then takes the matching `vX.Y.Z` tag.
- The checks of a pull request must pass before its merge, by squash, on a branch
  up to date with `main`.

## Releases

1. Wait until the checks of the last commit of `main` have passed.
2. Draft a release whose tag is `v` followed by the `version` of
   `manifest.json`, write its notes, and save it as a draft.
3. Run the Release workflow by hand on `main`: it checks the workflows of the
   commit and the versions, adds the archive to the draft and publishes it, which
   creates the tag.

## Specific to this integration

Everything above is shared: only this section is written here.

### Code

- Keep the `client` package free of any Home Assistant import, and independent
  of the device family: it is tested on its own.
- Never log session keys nor stream URLs holding credentials, and keep them out of
  the diagnostics.
- The integration is released under the MIT license: never copy code from a
  project whose license is not compatible with it, such as a GPL library.

### Tests

- The devices are simulated at the HTTP level: the real client runs on a session
  answered by the HTTP mock of Home Assistant. `tests/fake_device.py` describes
  what a device answers, and the `tests/wire_*.py` fakes perform the login and
  the cipher of each transport. Device fixtures live in `tests/fixtures`, with
  made-up credentials, addresses and names.
- `tests/test_faults.py` replays the setup, a refresh, writes and a cycle of
  trigger logs with one fault at one step: one fault of each family per class
  of step runs with the other tests, and every fault at every step only with
  the `exhaustive` marker, which the nightly workflow selects:

  ```shell
  .venv/bin/pytest -m exhaustive tests/test_faults.py
  ```

- A pull request runs the whole suite in two parts, at the same time:
  `Validate / Tests` runs every test but those marked `long`, and measures the
  coverage, which has to be full without them; `Validate / Long tests` runs the
  others.

- Six workflows run the tests on a schedule, five of them further than for a pull
  request:

  | Workflow | When | What it runs | On a failure |
  |---|---|---|---|
  | `validate.yml` | Every night | The checks of a pull request, on the latest Home Assistant | The run fails |
  | `faults.yml` | Every night | Every fault of the fault plan at every step | The run fails |
  | `conformance.yml` | Every night, and before each release for the replay | The replay of answers captured from real devices, the property tests with many more examples, and the random histories of a hub entry | One issue is opened, or updated |
  | `flaky.yml` | Every night | The whole suite in three random orders, and fifty repetitions of the modules that depend the most on tasks, time and the registries | The run fails |
  | `mutation.yml` | Every week | Mutation testing of the client | The run fails when a mutant has no verdict, and an issue is opened, or updated, when a module loses more than two points |
  | `preview.yml` | Every week | The tests on the development version of Home Assistant, without comparing the snapshots nor running the tests marked `long` | The run fails |

  A test that compares snapshots cannot be repeated, since a snapshot is named
  after the id of its test: deselect it by name in `flaky.yml` when its module
  joins the repeated ones.

### Documentation

The [`docs`](docs/README.md) folder has two parts:

- The user guide, in [`docs/guide`](docs/README.md#user-guide), explains in
  detail how to set up and use the integration: supported devices,
  configuration, entities, examples, data updates, known limitations,
  troubleshooting, test status, security and privacy. The README at the root
  sums it up.
- The technical reference, in the rest of [`docs`](docs/README.md#technical-reference),
  describes what each Tapo and Kasa device type exposes and how it works:
  discovery, transports, logins, requests with their members and values,
  events, media, device behaviours and limits, and how the integration maps
  each feature to an entity.

Read the documents of a device type before working on it, and keep both
parts in step with the code: a change of behaviour updates the matching
documents of the user guide and of the technical reference, and the README
when it sums up what changed, in the same pull request.

### Supporting a new device

Support is added from what the device reports, which its diagnostics file
shows, or the debug logs of the setup when it cannot be added yet. Describe
the new entities in the platform they belong to, add their names to
the files of `translations/` and their icons to `icons.json`, add or
extend an anonymized fixture in `tests/fixtures`, update the entity tables
of `docs/guide/entities.md`, the support tables of `docs/guide/devices.md`
and of the README, and the summary of the README when a device type gains a
kind of entity, and record what the device exposes in the document of its
device type in `docs`.

### Releases

`release.yml` first replays the answers captured from real devices: a version that
fails this replay is not published.

When `release.yml` fails for a temporary reason, run it again. When the failure
needs a change, which a new Home Assistant can ask for as well, keep the draft,
merge the fix, and start again from the first step.

### Reporting issues

The issue forms also ask for the device model, kind and firmware.
