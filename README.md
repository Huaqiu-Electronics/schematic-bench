# Schematic Bench

Evaluate editable KiCad schematics in two tracks. **Generation** checks a newly laid-out circuit against its electrical reference and measures basic layout constraints. **Reconstruction** checks how faithfully a single-sheet drawing was recreated from an image.

| Track | Task input | Submission | Evaluation |
| --- | --- | --- | --- |
| Generation | Component symbols, pin-level netlist and optional global labels | Root `.kicad_sch` and any child sheets | Four deterministic hard checks, plus optional readability review |
| Reconstruction | Schematic PNG or JPEG | Single-sheet `.kicad_sch` | Mandatory checks and a 0–100 diagnostic score under the v7 policy |

Both deterministic evaluators run locally without an account. The Codex CLI and a model provider are needed only for the selected model-driven commands.

See [scoring policies](docs/scoring.md) for the checks and score breakdowns.

## Install

Install Python 3.12 or 3.13, [uv](https://docs.astral.sh/uv/), and the [Huaqiu KiCad 10.0.7 build for Windows](https://github.com/Huaqiu-Electronics/kicad-win-builder/releases/tag/10.0.7). Reconstruction and historical data preparation require the exact `10.0.7` CLI version. The generation scorer records the CLI version used. For comparable scores, run both tracks with the same build.

Put `kicad-cli` on your `PATH`, set `KICAD_CLI`, or supply `--kicad-cli` with its full path. Run the commands below from the repository root.

```text
git clone https://github.com/Huaqiu-Electronics/schematic-bench.git
cd schematic-bench
uv sync --locked
uv run sch-bench doctor
```

## Try both evaluators

The demo is a two-resistor circuit. Its reference is also a passing candidate. The supplied `broken.kicad_sch` removes the connecting wire and should fail both tracks.

```text
uv run sch-bench generation evaluate --candidate examples/demo/reference.kicad_sch --reference examples/demo/reference.kicad_sch --out runs/demo-generation
uv run sch-bench reconstruction evaluate --candidate examples/demo/reference.kicad_sch --reference examples/demo/reference.kicad_sch --source-image examples/demo/source.png --out runs/demo-reconstruction
```

Use a fresh output directory for each run. Generation writes JSON and HTML reports, `hard-checks.json`, and the exported netlists. It uses exit codes `0` for pass, `1` for a hard-check failure, and `2` for incomplete evaluation or a setup error. Reconstruction writes JSON, HTML and Markdown reports with rendered evidence. Its JSON contains the mandatory check results and the diagnostic score. An optional source image adds report context. The actual score compares the reference and candidate CAD files.

## Evaluate the historical cases

The repository includes 19 cases across three candidate groups per track, for 114 candidate files. The original netlist-to-schematic inputs are bundled under [`cases/generation-inputs/`](cases/generation-inputs/). See [the case inventory and source attribution](cases/README.md) for the group names and reference provenance.

```text
uv run sch-bench prepare-data --out data/historical
uv run sch-bench generation batch --candidates cases/generation --references data/historical/references --out runs/generation-batch
uv run sch-bench reconstruction batch --candidates cases/reconstruction --references data/historical/references --out runs/reconstruction-batch --workers 4
```

The preparation command downloads the upstream CAD and PNG assets, verifies their pinned SHA-256 hashes and prepares version-compatible reference copies for scoring. Use `--generation-inputs` to extract task inputs from those prepared references when needed. The bundled task folders already contain the original generation inputs and are ready to use after cloning. If you have the original benchmark reference folder with the archived SHA-256 values, use `--local-references PATH` for byte-exact replay. The preparation report records which reference pairs match the historical archive byte-for-byte. The scorers preserve input bytes.

Both batch commands match each candidate filename to the same filename in the reference directory. The generation batch writes JSON, CSV and HTML summaries. The reconstruction batch writes JSON and HTML summaries with per-case score breakdowns. A completed batch can return a nonzero exit code when candidates fail or references cannot be scored. Consult `summary.html` or `summary.json` for the per-case statuses.

## Generate a candidate from the bundled netlist

Give the model one folder from `cases/generation-inputs/<case>/`. For example, [`046__jeffqchen_DC2VGA`](cases/generation-inputs/046__jeffqchen_DC2VGA) contains everything needed to define the circuit.

| File | Contents |
| --- | --- |
| `symbols.json` | Schematic BOM and symbol index keyed by reference designator. Each entry gives the relative symbol file, value, source library ID, and required units, body styles, and pin numbers. |
| `symbols/<ref>.kicad_sym` | One symbol library file per designator, including power symbols and flags. A multi-unit component stores its units in one file. |
| `netlist.json` | Fixed pin-level connectivity. Each net has a case-local `id`, optional KiCad `name`, a `kind` of `named`, `anonymous`, or `unconnected`, and a list of `{ "ref": "...", "pin": "..." }` endpoints. Reference designators and pin numbers are strings. `no_connect` lists pins that require an explicit no-connect marker. The file can also contain `hierarchical_labels`. |
| `global_labels.json` | Present when a case uses global labels. Each record gives label `text`, `shape`, `count`, and a `net` that refers to an `id` in `netlist.json`. |

The historical generation runs supplied **one plain-text prompt and one case folder**. The benchmark supplied no additional skills or predefined tools. The agent used its ordinary file and shell capabilities to create the schematic. The prompt confined design references to the supplied files and designated the installed KiCad CLI (`$KICAD_PATH`) as the only verification tool. The model chose component placement, routing, functional grouping, and any sheet boundaries. The reference schematic and scoring reports were kept out of the model's task inputs.

The [bundled generation prompt](src/schematic_bench/resources/generation-prompt.txt) is an English, workspace-relative version of those instructions. To rerun case `046`, use a clean Codex setup with no added skills or tools, set `KICAD_PATH` to your KiCad CLI executable, and start a new run. In PowerShell:

```powershell
$env:KICAD_PATH = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
uv run sch-bench codex run --track generation --input cases/generation-inputs/046__jeffqchen_DC2VGA --model YOUR_CODEX_MODEL --out runs/dc2vga
```

The runner stages the case files. The model writes `runs/dc2vga/workspace/candidate.kicad_sch` and any child sheets. Score the resulting files separately once you have the matching reference. The reference and the existing candidate group outputs are outside the staged case folder.

## Readability review

For generation, the four hard checks decide task status. A separate review evaluates ten readability criteria against the frozen per-task `applicability.json`. Reviewers provide a 0–3 score for every applicable criterion, an evidence location, the impact on reading the schematic, and a suggestion for any score below 3. A completed review is recomputed locally from those evidence records. See the [report format](docs/readability-report-format.md) and [rubric](src/schematic_bench/resources/rubric.md).

Import a human or model review with `generation evaluate --review review.json --applicability applicability.json`. This recomputes the aggregate score and combines it with the measured checks.

To have Codex review the demo, install and authenticate the [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode) and replace `YOUR_CODEX_MODEL` below with an available model ID.

```text
uv run sch-bench generation review --candidate examples/demo/reference.kicad_sch --applicability examples/demo/applicability.json --backend codex --model YOUR_CODEX_MODEL --out runs/demo-review
```

For an Anthropic-compatible Messages endpoint, use `--backend anthropic` with `ANTHROPIC_API_KEY` and optional `ANTHROPIC_BASE_URL`. To load them from a local file, run `uv sync --locked --extra anthropic` and specify `--env-file .env`. The review command sends rendered views and the task context to the selected provider. Use your own configuration and credential. An incomplete review or provider error leaves the readability score empty.

## Run a model with the Codex harness

Each invocation prepares a new task workspace with only its input files. Codex receives a versioned prompt and writes `candidate.kicad_sch` in that workspace. Pass `--reference` to run the deterministic evaluator after the candidate is generated.

```text
uv run sch-bench codex run --track generation --input examples/demo/generation --reference examples/demo/reference.kicad_sch --model YOUR_CODEX_MODEL --out runs/codex-generation
uv run sch-bench codex run --track reconstruction --input examples/demo/source.png --reference examples/demo/reference.kicad_sch --model YOUR_CODEX_MODEL --out runs/codex-reconstruction
```

The runner captures the Codex version, model, reasoning effort, input hashes and JSONL events. Use `--prompt` or `--profile` to reproduce the original instructions and tool configuration for a historical experiment. Candidate generation and readability judging use fresh, independent Codex sessions. A model rerun may yield a different candidate or review, even with the same settings.

## Development and licensing

Run `uv sync --locked --extra dev` and `uv run pytest`. The demo integration tests use KiCad when `KICAD_CLI` or `PATH` points to version 10.0.7.

The benchmark software and original demo are distributed under the [MIT License](LICENSE). See [case provenance](cases/README.md) for the historical artifacts and their upstream sources.
