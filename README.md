# BABU BOOST MANAGER 🎀

A standalone Discord bot for tracking current server boosters, assigning a booster role, posting boost announcements, and syncing existing boosters with a backfill command.

## Features

- Detects when a member starts or stops boosting.
- Assigns/removes the configured booster role.
- Optional boost announcement channel.
- SQLite persistence for tracked booster records.
- Admin-only backfill preview, sync, leak alias, and report commands.
- Slash commands:
  - `/boost setup`
  - `/boost perks`
  - `/boost stats`
  - `/boost leaderboard`
  - `/boost backfill preview`
  - `/boost backfill sync`
  - `/boost backfill leak`
  - `/boost backfill report`

## Requirements

- Python 3.10 or newer (Python 3.13 supported)
- A Discord application/bot
- Server Members Intent enabled in the Discord Developer Portal

## Run locally

1. Clone this repository.
2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env`.
4. Put your bot token in `.env` as `DISCORD_TOKEN`.
5. Run:

   ```bash
   python main.py
   ```

**Never commit `.env` or share your bot token.** The included `.gitignore` excludes `.env` and the SQLite database.

## Discord setup

In the Discord Developer Portal:

1. Create an application and add a bot.
2. Enable **Server Members Intent** under Privileged Gateway Intents.
3. Invite the bot using the `bot` and `applications.commands` OAuth2 scopes.
4. Give it View Channels, Send Messages, and Manage Roles permissions.
5. Move the bot's highest role above the booster role it will manage.

In your server, run `/boost setup` and choose the booster role. You can optionally choose an announcement channel.

## Backfill existing boosters

- `/boost backfill preview` scans the current member list and previews active boosters without changing roles or records.
- `/boost backfill sync` records current boosters and assigns the configured booster role. It also removes the managed role from previously tracked members who are no longer boosting.
- `/boost backfill leak` is an alias that lists current boosters; it does not modify roles.
- `/boost backfill report` reports the number of tracked records.

Backfill requires the Server Members Intent and the bot's ability to view/fetch members and manage the configured role.

## Important Discord API limitation

Discord exposes whether a member is currently boosting and the date of their current boost period, but it does not provide a reliable per-member count of how many boosts they contribute or a complete historical boost timeline. This bot therefore assigns one configured booster role based on current active status. Additional VIP/Royalty tiers require a separate, verified policy or manual configuration.

## Hosting

For a worker-style Python host, use the included `Procfile` (`worker: python main.py`) or set the start command to `python main.py`. Store `DISCORD_TOKEN` as a secret/environment variable in your host rather than committing it to GitHub.
