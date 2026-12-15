# User & CLI Guide

## Using the GUI

Launch the app with `.\usdopt-gui.cmd` (portable release) or `uv run usdopt-gui` (from source).

1. **Open a stage** — Browse, paste a path, or drag and drop a `.usd`, `.usda`, or `.usdc` file into **Input USD**. Press `Enter` (or click away) to load the scene hierarchy, refresh the default output path, and run stage diagnostics. The app remembers the last committed input and output paths across launches.
2. **Set the scope (optional)** — Select one or more prims in the **Scene** tab (`Ctrl`- or `Shift`-click for multi-select) to target only those prims and all of their descendants (including any descendants truncated in the tree preview). Click **Clear selection** to target the whole stage.
3. **Choose a workflow** — Pick **Safe Cleanup**, **Geometry Optimization**, or **Find Overlaps** and review the operation list and output path. Any operation that cannot safely run on a sub-hierarchy (such as material deduplication in **Safe Cleanup**) is marked as skipped.
4. **Compare with Scene Audit (optional)** — For Safe Cleanup or Geometry Optimization, check this option and choose an output file different from the input. The app uses a [separate Scene Audit installation](#compare-the-input-and-output). Optimization follows the selected prim scope. The audit compares the entire input and output stages.
5. **Run** — Click **Run** (or press `Ctrl+Enter`). Existing output files prompt for confirmation before overwrite. Use **Open output folder** when a write job finishes.

### Result tabs

- **Overview** — Displays the loaded stage, active scope, selected workflow, latest run result, and the **Stage Statistics** table (prim counts, inactive/invisible counts, faces, and vertices collected automatically in a temporary directory when a stage is loaded).
- **Scene** — Bounded prim hierarchy with schema types and composition badges.
- **Audit** — Appears after an audited copy is saved. Filter by change or severity, then select a row for its path, code and message. **Select prim** or a double-click replaces the next run's scope with that prim in the input hierarchy. If the prim only exists in the output or falls outside the loaded hierarchy, the current scope stays intact. Use **Clear selection** in Scene to return to the whole stage.
- **Analysis** — Appears when **Find Overlaps** produces structured mesh-overlap findings.
- **Log** — Shows startup and scope messages when a run begins, then appends the worker log tail (up to 80 lines), diagnostic output, or structured operation results once the worker process exits.

### Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+O` | Browse for an input USD file |
| `Ctrl+Enter` | Run the selected workflow |
| `Esc` | Cancel the running workflow |

---

## Using the CLI

In PowerShell, use `.\usdopt.cmd` from the extracted portable folder (or `uv run usdopt` from a source checkout):

```powershell
# Check runtime environment and operation discovery
.\usdopt.cmd doctor

# Optimize a single USD stage (defaults to --preset safe_publish; use --dry-run to validate only)
.\usdopt.cmd optimize --input "C:\path\asset.usda" --output "C:\path\asset.opt.usda" --force

# Scope optimization or analysis to specific prim hierarchies
.\usdopt.cmd optimize --input "C:\path\asset.usda" --prim-path /World/Props --prim-path /World/Hero

# Run a read-only overlap check and write a JSON report (supports --json for stdout output)
.\usdopt.cmd optimize --input "C:\path\asset.usda" --preset find_overlaps --json

# Optimize multiple files into one directory
.\usdopt.cmd batch --input "C:\path\a.usda" --input "C:\path\b.usda" --output-dir "C:\path\out" --preset safe_publish

# Inspect available presets (add --all to include developer presets) and operations
.\usdopt.cmd list-presets
.\usdopt.cmd show-preset safe_publish
.\usdopt.cmd list-ops
```

### Compare the input and output

Check **Compare with Scene Audit** in the GUI or use `usdopt optimize --audit` to run [USD Scene Audit](https://github.com/Ahmed-Hindy/usd-scene-audit)
before and after a single-file optimization. Both interfaces require a separate
`usd-audit` installation supporting schema 2 and baselines. The portable app
does not bundle it. Keep its Python environment separate so the two OpenUSD
builds load in different processes.

For example, from a checkout of the app with a sibling Scene Audit checkout,
run these PowerShell commands. The first command prepares the audit environment.

```powershell
uv --system-certs sync --project ../usd-scene-audit --locked --no-dev
$env:USD_AUDIT_EXECUTABLE = (Resolve-Path "../usd-scene-audit/.venv/Scripts/usd-audit.exe").Path
uv --system-certs run usdopt optimize --input "C:\assets\chair.usda" --output "C:\publish\chair.usda" --audit
```

The app also looks for `usd-audit` on PATH. It uses the input's discovered
audit policy and suppressions for both stages. When there is no input policy,
the output directory's settings are ignored. Start the GUI from the shell where
you set the environment variable. Both interfaces save the following files next to the output.

- `<output>.audit-before.json` contains the input baseline.
- `<output>.audit.json` contains new findings and counts of new, fixed and
  unchanged identities. A change in count alone keeps the same identity.

The GUI also saves `<output>.audit-after.json` with the complete output findings.
**Report folder** opens their directory. The GUI prompts before replacing the
copy or any of these reports.

**Audit passed** means no new errors were found. Existing issues and new
warnings can still appear. **Audit failed** means the copy introduced errors.
**Audit incomplete** means the copy was saved but the comparison could not
finish, for example after cancellation. A missing auditor stops the run before
optimization. Uncheck the option to run without auditing.

The command returns 0 when no new error identities appear. New errors or a
failed command return 1. Check the console and audit report to distinguish
these cases. The optimized copy remains available for inspection after a
failed comparison. Use a distinct output path. The option rejects dry runs,
diagnostic presets and in-place changes. Existing reports require `--force`.

### Reports and logs

- **Write jobs** (`safe_publish`, `geometry_optimization`) write the optimized USD file, `<output>.report.json`, and `<output>.log`.
- **Read-only jobs** (`diagnostics`, `find_overlaps`) and `--dry-run` jobs write `<input_stem>.<preset>.report.json` (when `--output` is omitted for read-only presets) or `<output>.report.json` only (no USD derivative or `.log` file is written).
- **Inspection commands** (`doctor`, `list-presets`, `show-preset`, `list-ops`, `report-summary`) print to stdout without writing report or log files. Pass `--json` to `doctor`, `list-presets`, `optimize`, `batch`, or `report-summary` for machine-readable output.

Each `<output>.report.json` records the normalized `prim_paths` (empty for whole-stage runs), executed `operations`, structured `operation_results`, duration, and warnings.

To summarize a directory of JSON reports as a text table or JSON payload:

```powershell
.\usdopt.cmd report-summary --reports-dir reports/smoke-tests
.\usdopt.cmd report-summary --reports-dir reports/smoke-tests --json
```

Because read-only presets (`diagnostics`, `find_overlaps`) do not export a USD file, their output file size appears as `missing` in the summary table.
