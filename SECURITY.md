# Security Policy

## Supported versions

Security fixes are provided for the latest minor release:

| Version | Supported |
| --- | --- |
| 0.5.x | Yes |
| < 0.5 | No |

## Reporting a vulnerability

Please report security issues privately through GitHub Security Advisories for this
repository (the repository URL will be added here once it is published). Do not open a
public issue for vulnerabilities that include exploit details, secrets, or private paths.

Include in your report:

- affected version (`mini --version`),
- operating system and Python version,
- a minimal reproduction or description of impact,
- whether the issue involves the approval hook, command policy, project trust, MCP
  configuration, or audit logging.

## Handling secrets

- Never paste API keys into issues, pull requests, logs, or shell commands. Use environment
  variables (`MINI_API_KEY` / `OPENAI_API_KEY`) or a local `config.toml` that is not shared.
- Audit log values are redacted for common credential patterns, but file bodies are elided
  only for `content` / `old_string` / `new_string`; review `audit.jsonl` before sharing it.
- On POSIX systems `~/.mini-agent/audit.jsonl` is created with `0o600` permissions where
  supported. Protect `~/.mini-agent/config.toml` yourself if it stores an API key.

## Scope notes

The approval modes, path validation, command policy, and project trust are guardrails
against accidents, not a sandbox. `bash` can still execute arbitrary commands inside the
permissions of the user running mini-agent. Use OS-level isolation (containers, dedicated
users) when running untrusted prompts or tools.
