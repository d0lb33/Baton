# Development notes

The [operation map](PROTOCOL.md) connects the live provider to its CLI
and MCP tools. The Python files in this folder are optional developer
diagnostics. Ordinary installation and mail access do not require them.

Run from the repository root with Python 3.13 and uv.

```sh
uv sync --all-packages --locked
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m scripts.check_hx_map
```

Tests use synthetic peers and temporary storage. Use synthetic fixtures
for contributions. Keep real email, addresses, provider references, local
databases, traffic captures and credentials out of commits and bug reports.
Only inspect mailboxes you are authorized to use. Never infer success from
an ambiguous response or retry an uncertain mailbox change automatically.
