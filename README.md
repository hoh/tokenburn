TokenBurn tracks local OpenAI Codex usage from the data Codex already writes to
disk. It is inspired by https://github.com/getagentseal/codeburn, but keeps the
first version deliberately small: local files in, Textual dashboard out.

## Run

```sh
nix run .#
```

Useful one-shot modes:

```sh
nix run .# -- --once
nix run .# -- --json --period 7d
```

In the Textual dashboard, use `o` and `f` to switch between the overview and
shell-failure views. Use `t`, `7`, `3`, `m`, and `a` to switch periods. Use `r`
to refresh and `q` to quit.

## What It Reads

TokenBurn reads `$CODEX_HOME` or `~/.codex`:

- `state_5.sqlite` for Codex thread metadata.
- `sessions/**/*.jsonl` for token snapshots, tool calls, shell commands, and
  timing events.

It keeps an incremental SQLite cache in `$XDG_STATE_HOME/tokenburn`. The cache
stores metadata, counts, timings, and output sizes, not raw command output.

## Cost

Codex local state exposes token usage, not invoice data. TokenBurn estimates an
API-equivalent total from public OpenAI model prices when the model is known and
the log contains input/output token splits. Local, custom, unlisted, and
incomplete sessions are counted as unpriced instead of guessed.

The estimate uses standard short-context token rates. It does not include Batch,
Flex, Priority, regional processing, tool-call fees, or hosted container fees
because Codex logs do not currently expose enough billing dimensions for those.

## Tests

```sh
nix flake check
```

Live Codex comparison:

```sh
nix develop -c python scripts/live_codex_check.py
```

The live check runs Codex once in default mode and once with
`--profile qwen36-llamacpp`. The qwen check is reported as skipped if the local
provider is unavailable.
