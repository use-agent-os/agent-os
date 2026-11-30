# Your first job: a scheduled report to Telegram

This is the fastest way to see AgentOS do real work for you. No wallet and no
funds are needed. When you finish, you have a scheduled job that asks the agent for a report
and sends it to your own Telegram chat. Whether the job runs as a report or as
a plain reminder depends on how you word the request (see step 5).

You need a Mac or Windows machine, a model API key (OpenRouter is the default),
and a Telegram account.

## 1. Install and open AgentOS

- **Mac:** download the `.dmg` from the
  [latest release](https://github.com/use-agent-os/agent-os/releases/latest),
  drag AgentOS into Applications and open it. The app is signed and notarized.
  On first launch, click **Install** on the setup screen to set up the engine.
  No terminal is needed.
- **Windows:** download the portable `.zip` from the
  [latest release](https://github.com/use-agent-os/agent-os/releases/latest)
  and unzip it. The build is not code-signed yet, so Windows SmartScreen shows
  a warning before it runs.
- **Terminal (any OS):** follow the Installation section of the
  [README](../README.md), then run `agentos onboard` and `agentos gateway run`.

## 2. Pick a provider and paste your API key

Follow the setup screen. Send one message in chat to confirm the agent answers.
Provider details are in [`configuration.md`](configuration.md).

## 3. Add Telegram as a channel

1. In Telegram, open a chat with @BotFather, create a new bot, and copy the bot
   token it gives you.
2. In AgentOS, open **Settings › Channels**, click **Add channel**, pick
   Telegram, paste the token, and save.

Terminal equivalent:

```sh
agentos channels add telegram --name personal --token <bot-token>
agentos gateway restart
agentos channels status personal
```

The bot token is a secret. Paste it only into AgentOS on your own machine.
See [`channels.md`](channels.md) for the full Telegram setup.

## 4. Pair your Telegram account

1. In Telegram, send any message to your new bot. It answers with a one-time
   8-character code.
2. In **Settings › Channels**, find the Telegram card and click **Pair** to
   approve the sender.

Terminal equivalent:

```sh
agentos channels pairing approve personal <CODE>
```

A code expires after one hour. Only paired accounts can talk to your agent.
See [Telegram Account Pairing](channels.md#telegram-account-pairing).

## 5. Ask for a scheduled report

In the Telegram chat with your bot, send:

```text
Every day at 8 AM, search the web for the top 3 AI news headlines and send me a short summary.
```

Add your own timezone to the request, for example "8 AM Europe/London".
Without a timezone, 8 AM means 08:00 UTC.

By default, a job created from a chat delivers its results to that same chat
(`mode: origin`, see [Asking the agent for a specific destination](scheduling.md#asking-the-agent-for-a-specific-destination)). You can
change the time and the topic to whatever you want to read every morning. A job
created this way can search and read the web. It cannot trade or touch a
wallet.

To check the job, open **Scheduled jobs** in the app (⌘⇧J on Mac), or run:

```sh
agentos cron list
```

If you create the job from the terminal instead, add `--job-kind agent_turn`.
Without it, the job is a plain reminder that repeats your text. See
[Job Kinds](scheduling.md#job-kinds).

## 6. Done

You are set when the first report arrives in Telegram. If it does not, see the
troubleshooting section below.

Good to know:

- Scheduled jobs run through the gateway on your machine, so AgentOS has to be
  running at the scheduled time.
- Each run is a normal agent turn and uses your model API key.

## If the report does not arrive

- **Is AgentOS running?** Scheduled jobs only fire while the gateway is up. Open
  the app, or run `agentos gateway run`. Check with `agentos gateway status`.
- **Is the job there, and what did it do?** Run `agentos cron list` to find the
  job ID, then `agentos cron runs <job-id>` to see each run and its output.
- **Is the timezone right?** A job without a timezone runs at that hour in UTC.
  Create the job again with your timezone in the request.
- **Is the job a reminder?** If the report only repeats your sentence, the job
  was created as a reminder. Create it again with `--job-kind agent_turn` from
  the terminal, or ask again in chat.
- **Is the channel connected?** Run `agentos channels status personal`.

Scheduling details are in [`scheduling.md`](scheduling.md).

## Next step

When you are ready, try a small wallet action. Start with small amounts. See
[`features/trading.md`](features/trading.md) and [`features/agentic-trading.md`](features/agentic-trading.md).

---

[Docs index](README.md) · [Quickstart](quickstart.md) · [Channels](channels.md) · [Scheduling](scheduling.md)
