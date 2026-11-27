# Pipeline profiles

A profile names one implementation per stage, plus its parameters. Run any
command with it:

```bash
uv run contextly --profile profiles/baseline.toml ingest examples/corpus
uv run contextly --profile profiles/baseline.toml query "How long is the refund window?"
```

`PROFILE=profiles/baseline.toml` does the same through the environment.
Keys the profile sets override the environment. Tables (`[ingest]`,
`[retrieve]`, ...) only group keys for reading; every key is a `Settings`
field, and an unknown key is an error.

`uv run contextly components` lists every registered implementation.
