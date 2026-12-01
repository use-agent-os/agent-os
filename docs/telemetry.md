# Telemetry: the anonymous activation ping

AgentOS sends **no usage data by default**. There is one optional, anonymous
ping you can turn on. It exists so the team can tell whether people who
install AgentOS get as far as a scheduled job that reports to a chat channel.

## Turn it on or off

It is **off** unless you enable it:

```toml
[observability]
activation_ping = true
```

or set `AGENTOS_OBSERVABILITY_ACTIVATION_PING=1`, or run
`agentos config set observability.activation_ping true`. This is an
owner-only setting (an agent cannot change it), so after editing the config file by hand run
`agentos config reload` to apply it.

It is always off when `DO_NOT_TRACK=1` is set in the environment of the gateway
process, or when the key is `false`.

## What is sent

A `POST` to `https://useagentos.dev/api/ping` with exactly three keys:

```json
{"event": "first_job_delivered", "os": "mac", "v": "1.2.3"}
```

- `event` is `first_job_delivered` (once per install, the first time a scheduled
  job delivers its result to a chat channel such as Telegram or Discord, not the
  web chat) or `active_week` (at most once per ISO week that had such a delivery).
- `os` is `mac`, `windows` or `linux`.
- `v` is the AgentOS version.

A small marker file (`~/.agentos/state/activation_ping.json`) records that the first event
was sent and the last week reported, so nothing is sent twice.

## What is never sent

No install id or machine id, no wallet address, no job name or content, no prompt,
no channel name or chat id, no API key, no model or provider name.

## Notes

- Network errors are ignored and never affect a job run.
- The receiving server is a normal web server, so it sees your IP address as any
  website does. The endpoint forwards only a fixed placeholder user agent to its
  cookie-less web analytics counter, not your IP address or cookies, and the
  project does not link events to a person.
