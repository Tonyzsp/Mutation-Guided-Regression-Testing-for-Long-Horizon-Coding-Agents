# Checkpoint-package release artifact

This is the benchmark input asset for the current 36-task study. The raw archive is distributed through the repository's [rq1-full-36x1 GitHub Release](https://github.com/Tonyzsp/Mutation-Guided-Regression-Testing-for-Long-Horizon-Coding-Agents/releases/tag/rq1-full-36x1), not as a Git blob. The active three-suite protocol is [docs/rq1_final_three_suite_protocol.md](../docs/rq1_final_three_suite_protocol.md).

`rq1_full_36x1_checkpoint_packages.tar.xz` is the distributable benchmark input. It is deliberately ignored by Git: at 132 MB it exceeds GitHub's ordinary 100 MB per-file limit. Download the existing Release asset; do not add the archive to a source commit.

| Field | Value |
| --- | --- |
| Archive | `rq1_full_36x1_checkpoint_packages.tar.xz` |
| Compression | tar + xz |
| Compressed size | 138,148,992 bytes (132 MiB) |
| Packages | 196 source-checkpoint packages across 36 tasks |
| SHA-256 | `eaf48ab1c7cb73e31d329cd49ba3d055f4f52b1571be605bb6fa8fa42301243a` |

Each sanitized package has this form:

```text
checkpoint_packages_rq1_full_36x1/<task>/C<n>/
  workspace/              # Agent code snapshot at C<n>
  specification.md        # Specification at C<n>
  base_tests/             # Official tests visible through C<n> only
  problem_config.yaml
  agent_run_manifest.json
  package.json            # Conforms to schemas/checkpoint_package.schema.json
```

The published Release archive is an upstream source artifact, not a generator-ready
input: it includes upstream `hidden` groups and test data from later checkpoints in
some packages. Isolate those files before use. The prepared local dataset records the
separation in `data/checkpoints/ISOLATION_MANIFEST.json`; only
`data/checkpoints/checkpoint_packages_rq1_full_36x1/` is a legal generator input.
Hidden data is under `data/hidden_tests/`, future-checkpoint data under
`data/future_tests/`, and deferred `file_backup/errors` data under
`data/excluded_tests/`. Validate the prepared packages with
`python scripts/validate_checkpoint_package.py` before generation.

After isolation, each package excludes evaluation reports, hidden test cases,
deferred error cases, later test data, reference solutions, raw agent conversation
logs, and later checkpoint workspaces. A test generator working on `C<n>` must use
only that package, not a later `C<n+1>` directory.

## Download and extract

Download the archive from the GitHub Release and verify the SHA-256 shown above.
Extract it under the ignored `data/checkpoints/` directory. When starting from the raw archive, run `python scripts/isolate_checkpoint_tests.py --apply` followed by `python scripts/validate_checkpoint_package.py`. Do not give the raw archive tree to a generator. Isolation moves hidden, excluded, and later-checkpoint files to separate roots, then updates package and isolation manifests. If the working directory already contains the sanitized package tree and a valid isolation manifest, run only the validator; do not apply isolation twice.

On Linux, macOS, or WSL:

```bash
sha256sum rq1_full_36x1_checkpoint_packages.tar.xz
mkdir -p data/checkpoints
tar -xJf rq1_full_36x1_checkpoint_packages.tar.xz -C data/checkpoints
python scripts/isolate_checkpoint_tests.py --apply
python scripts/validate_checkpoint_package.py
```

On Windows, use 7-Zip to extract the `.xz` and then the resulting `.tar` into
`data\\checkpoints`, then run the two Python commands above. Do not commit the
extracted directory.
