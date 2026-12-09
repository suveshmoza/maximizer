# Maximizer benchmark

Compare session cost, API calls, code size, and pass rate across prompt variants.

From the repo root, run the offline self-test and then a quick benchmark with an authenticated agent CLI.

```sh
python3 -m benchmarks.run --selftest
python3 -m benchmarks.run --runtime codex --quick
```

The default arms are `baseline`, `terse`, and `maximizer`. Other runtimes are `claude`, `cursor`, and `grok`. Run `python3 -m benchmarks.run --help` for options.

To include Caveman and Ponytail, run setup once and then use `--compare`.

```sh
python3 -m benchmarks.run --setup
python3 -m benchmarks.run --runtime codex --quick --compare
```

Setup uses Git to fetch missing skills into `.research/`. It reuses existing copies and honors `CAVEMAN_SKILL` and `PONYTAIL_SKILL` paths to local `SKILL.md` files.

Use `--model` to pass a model to the agent CLI. Omit it to use the CLI default.

Results are saved in `benchmarks/runs/<stamp>/`. Start with `RESULTS.md` or use `results.json` for per-session data.
