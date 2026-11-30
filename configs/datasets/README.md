# Dataset configs per experiment

Each file sets only the prompt inputs of one experiment in `docs/experiments.md`; the
rest comes from the `datasets:` section of `configs/project.yaml`. Choose the senators
on the command line, e.g.:

```bash
uv run synth-senate make-dataset --name A1-C001035 --config configs/datasets/A1.yaml --bioguide-id C001035
```

S1, S2, P2 and G1-G4 use the defaults (all inputs), so they need no file. Command-line
flags override a file (README "Make a dataset").
