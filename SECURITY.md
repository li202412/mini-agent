# Security Policy

## Supported versions

Security fixes are provided for the latest minor release:

| Version | Supported |
| --- | --- |
| 0.12.x | Yes |
| < 0.12 | No |

## Reporting a vulnerability

Please report security issues privately through
[GitHub Security Advisories](https://github.com/li202412/minicoding/security/advisories/new).
Do not open a public issue for vulnerabilities that include exploit details, secrets, or private
paths.

Include in your report:

- affected version (`mini --version`),
- operating system and Python version,
- a minimal reproduction or description of impact,
- whether the issue involves the approval hook, command policy, project trust, MCP
  configuration, or audit logging.

## Handling secrets

- Never paste API keys into issues, pull requests, logs, or shell commands. Use environment
  variables (`MINI_API_KEY` / `OPENAI_API_KEY`) or a local `config.toml` that is not shared.
- Error messages and audit log values are redacted for common credential patterns
  (`api_key` / `token` / `secret` / `password` assignments, `Bearer ...`, `sk-...`); HTTP
  error bodies, SSE error frames, `request failed` errors, renderer `AgentError` output, and
  CLI errors all pass through `mini_ai.redact.redact_secrets`. Model output and tool result
  bodies are not globally redacted (to avoid corrupting code), so review transcripts before
  sharing them.
- Audit log values elide file bodies (`content` / `old_string` / `new_string` are stored as
  `<N chars>`); review `audit.jsonl` before sharing it.
- On POSIX systems `~/.minicoding/audit.jsonl` is created with `0o600` permissions where
  supported, and the audit log rotates at 5 MB keeping up to 3 backups
  (`audit.jsonl.1`..`.3`). `mini` logs a warning when `config.toml` is readable by other
  users; run `chmod 600 ~/.minicoding/config.toml` if it stores an API key.

## Automated security checks

The `Security` GitHub Actions workflow runs on pushes to `main`, on pull requests, weekly, and
on demand:

- `bandit -q -r src` for static security analysis,
- `pip-audit` against the exported runtime requirements,
- `gitleaks` secret scanning.

Workflows are linted with `actionlint` in CI. Run the same checks locally with:

```bash
uvx bandit -q -r src
uv export --frozen --no-dev --no-hashes -o requirements-audit.txt
uvx pip-audit -r requirements-audit.txt
```

## Scope notes

The approval modes, path validation, command policy, and project trust are guardrails
against accidents, not a sandbox. By default (`sandbox = "local"`) `bash` executes arbitrary
commands with the permissions of the user running minicoding.

Optional container isolation is available through `sandbox = "docker"` (or `--sandbox docker`
/ `MINI_SANDBOX=docker`): each `bash` command runs in a throwaway container with networking
disabled, memory/CPU/PID limits, `no-new-privileges`, and only the workspace mounted at
`/workspace`. This reduces blast radius but is still not a complete security boundary — the
container shares the host Docker daemon, the mounted workspace is writable, and the image is
used as-is; pin and audit your own image for untrusted prompts.

Workspace file tools (`read` / `write` / `edit` / `glob` / `grep`) resolve every path
before acting and reject anything that lands outside the workspace root, including
`../` traversal and symlinks that point outside the workspace. `grep` additionally
resolves each walked entry and skips escaping symlinked files (`tests/test_path_safety.py`).
