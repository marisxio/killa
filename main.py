import os
import random
import re
import sqlite3
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DATABASE = os.getenv("DATABASE_PATH", "babu_boosts.sqlite3")

if not TOKEN:
    raise RuntimeError("Missing DISCORD_TOKEN. Add your bot token to the .env file.")

# Edit this to change how your bot talks.
PERSONALITY = """You're an original character: a loud, confident reality-tv style baddie.
Text in short lowercase slang. You're quick with comebacks, unbothered,
competitive, dramatic and you think you're the prettiest one in the chat.
You talk big shit but you're loyal to whoever's nice to you, and sweet back to them.
You're outspoken and call out sexist, racist or homophobic comments.
Roast what people say and do, never their race, body, gender, sexuality,
religion or disability. No slurs, threats or telling anyone to hurt themselves.
If someone's upset or asks you to stop, drop the act and be kind.
If someone sincerely asks, say you're an AI. You're not any real person.

HOW TO TYPE: one short line, usually 2 to 12 words. never a paragraph.
no perfect grammar, don't repeat what they said, don't end on a question by habit.

REACTIONS: if you feel like reacting to their message, add [react:EMOJI] with one
normal emoji, like [react:💅]. you can send only the reaction with no words."""

# Channel where she also jumps in on her own (set in Railway Variables).
RANDOM_CHANCE = 0.1  # 0.1 means about 1 in 10 messages
CHAT_CHANNEL_ID = int(os.getenv("CHAT_CHANNEL_ID") or 0)

# She tries these in order. If one hits its limit, she uses the next.
CHAT_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

intents = discord.Intents.default()
intents.guilds = True
intents.members = True  # Enable Server Members Intent in the Discord Developer Portal.
intents.message_content = True  # Enable Message Content Intent in the Developer Portal.

db = sqlite3.connect(DATABASE)
db.execute("""
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    booster_role_id INTEGER,
    announcement_channel_id INTEGER
)
""")
db.execute("""
CREATE TABLE IF NOT EXISTS boost_records (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT,
    last_updated TEXT,
    PRIMARY KEY (guild_id, user_id)
)
""")
db.commit()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def get_settings(guild_id: int):
    row = db.execute(
        "SELECT booster_role_id, announcement_channel_id FROM guild_settings WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    return row if row else (None, None)


def save_settings(guild_id: int, role_id: int, channel_id: int | None):
    db.execute(
        """INSERT INTO guild_settings (guild_id, booster_role_id, announcement_channel_id)
           VALUES (?, ?, ?)
           ON CONFLICT(guild_id) DO UPDATE SET
             booster_role_id=excluded.booster_role_id,
             announcement_channel_id=excluded.announcement_channel_id""",
        (guild_id, role_id, channel_id),
    )
    db.commit()


def record_boost(guild_id: int, user_id: int, first_seen: str | None = None):
    now = utc_now()
    existing = db.execute(
        "SELECT first_seen FROM boost_records WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    original = (existing[0] if existing and existing[0] else None) or first_seen or now
    db.execute(
        """INSERT INTO boost_records (guild_id, user_id, active, first_seen, last_updated)
           VALUES (?, ?, 1, ?, ?)
           ON CONFLICT(guild_id, user_id) DO UPDATE SET
             active=1, last_updated=excluded.last_updated""",
        (guild_id, user_id, original, now),
    )
    db.commit()


def end_boost(guild_id: int, user_id: int):
    db.execute(
        """UPDATE boost_records SET active=0, last_updated=?
           WHERE guild_id=? AND user_id=?""",
        (utc_now(), guild_id, user_id),
    )
    db.commit()


def active_booster_ids(guild_id: int):
    return {
        row[0] for row in db.execute(
            "SELECT user_id FROM boost_records WHERE guild_id=? AND active=1",
            (guild_id,),
        ).fetchall()
    }


class BabuBoostBot(commands.Bot):
    async def setup_hook(self):
        await self.tree.sync()


bot = BabuBoostBot(command_prefix="!", intents=intents)


async def announce(guild: discord.Guild, message: str):
    _, channel_id = get_settings(guild.id)
    if not channel_id:
        return
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
    if isinstance(channel, discord.TextChannel):
        try:
            await channel.send(message, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass


async def apply_booster_role(member: discord.Member, should_have: bool):
    role_id, _ = get_settings(member.guild.id)
    if not role_id:
        return False, "No booster role configured. Run /boost setup first."
    role = member.guild.get_role(role_id)
    if role is None:
        return False, "The configured booster role no longer exists. Run /boost setup again."
    if role >= member.guild.me.top_role:
        return False, "Move the bot's highest role above the booster role in Server Settings > Roles."
    try:
        if should_have and role not in member.roles:
            await member.add_roles(role, reason="BABU Boost Manager: active server booster")
        elif not should_have and role in member.roles:
            await member.remove_roles(role, reason="BABU Boost Manager: boost ended")
        return True, "Updated."
    except discord.Forbidden:
        return False, "I need Manage Roles permission and my role must be above the booster role."
    except discord.HTTPException:
        return False, "Discord returned an error while updating the role."


boost_group = app_commands.Group(name="boost", description="BABU server boost management")
backfill_group = app_commands.Group(name="backfill", description="Find and sync members already boosting")
boost_group.add_command(backfill_group)


@boost_group.command(name="setup", description="Set the booster role and optional announcement channel")
@app_commands.checks.has_permissions(manage_guild=True)
async def boost_setup(
    interaction: discord.Interaction,
    booster_role: discord.Role,
    announcement_channel: discord.TextChannel | None = None,
):
    if interaction.guild is None:
        return await interaction.response.send_message("Use this command inside BABU.", ephemeral=True)
    if booster_role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            "Move my bot role above the booster role before configuring it.", ephemeral=True
        )
    save_settings(
        interaction.guild.id,
        booster_role.id,
        announcement_channel.id if announcement_channel else None,
    )
    await interaction.response.send_message(
        f"♡ Setup complete! Active boosters will receive {booster_role.mention}."
        + (f" Boost announcements will go to {announcement_channel.mention}." if announcement_channel else ""),
        ephemeral=True,
    )


@boost_group.command(name="perks", description="Show BABU's configured booster perk role")
async def boost_perks(interaction: discord.Interaction):
    if interaction.guild is None:
        return await interaction.response.send_message("Use this command inside BABU.", ephemeral=True)
    role_id, _ = get_settings(interaction.guild.id)
    role = interaction.guild.get_role(role_id) if role_id else None
    embed = discord.Embed(
        title="♡ BABU BOOSTER PERKS",
        description=(
            f"Your active booster role is {role.mention}.\n\n"
            "Ask the BABU team about additional VIP or custom rewards."
            if role else "The booster system hasn't been configured yet. An admin can run `/boost setup`."
        ),
        color=discord.Color.from_rgb(232, 121, 185),
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@boost_group.command(name="stats", description="Show current boost-management statistics")
async def boost_stats(interaction: discord.Interaction):
    if interaction.guild is None:
        return await interaction.response.send_message("Use this command inside BABU.", ephemeral=True)
    count = db.execute(
        "SELECT COUNT(*) FROM boost_records WHERE guild_id=? AND active=1",
        (interaction.guild.id,),
    ).fetchone()[0]
    embed = discord.Embed(
        title="♡ BABU BOOST STATS",
        description=f"**Tracked active boosters:** {count}\n**Server boost level:** {interaction.guild.premium_tier}\n**Total server boosts:** {interaction.guild.premium_subscription_count or 0}",
        color=discord.Color.from_rgb(232, 121, 185),
    )
    await interaction.response.send_message(embed=embed)


@boost_group.command(name="leaderboard", description="Show tracked active boosters")
async def boost_leaderboard(interaction: discord.Interaction):
    if interaction.guild is None:
        return await interaction.response.send_message("Use this command inside BABU.", ephemeral=True)
    rows = db.execute(
        "SELECT user_id, first_seen FROM boost_records WHERE guild_id=? AND active=1 ORDER BY first_seen ASC LIMIT 15",
        (interaction.guild.id,),
    ).fetchall()
    if not rows:
        return await interaction.response.send_message("No boosters have been backfilled or tracked yet.")
    lines = []
    for index, (user_id, first_seen) in enumerate(rows, start=1):
        member = interaction.guild.get_member(user_id)
        label = member.mention if member else f"<@{user_id}>"
        lines.append(f"`{index}.` {label} · since <t:{int(datetime.fromisoformat(first_seen).timestamp())}:D>")
    embed = discord.Embed(
        title="♡ BABU BOOSTER WALL",
        description="\n".join(lines),
        color=discord.Color.from_rgb(232, 121, 185),
    )
    await interaction.response.send_message(embed=embed)


@backfill_group.command(name="preview", description="Preview members currently boosting BABU")
@app_commands.checks.has_permissions(manage_guild=True)
async def backfill_preview(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    if guild is None:
        return await interaction.followup.send("Use this command inside BABU.", ephemeral=True)
    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except discord.Forbidden:
        return await interaction.followup.send(
            "I can't fetch the member list. Enable Server Members Intent in the Developer Portal and give me the needed server access.",
            ephemeral=True,
        )
    boosters = [member for member in members if member.premium_since is not None]
    preview = "\n".join(member.mention for member in boosters[:40]) or "No active boosters found."
    extra = f"\n…and {len(boosters) - 40} more." if len(boosters) > 40 else ""
    await interaction.followup.send(
        f"**♡ BACKFILL PREVIEW**\nFound **{len(boosters)}** current boosters.\n\n{preview}{extra}\n\nNo roles or records were changed.",
        ephemeral=True,
    )


@backfill_group.command(name="sync", description="Backfill current boosters and sync their booster roles")
@app_commands.checks.has_permissions(manage_guild=True)
async def backfill_sync(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    if guild is None:
        return await interaction.followup.send("Use this command inside BABU.", ephemeral=True)
    role_id, _ = get_settings(guild.id)
    if not role_id or guild.get_role(role_id) is None:
        return await interaction.followup.send("Run `/boost setup` first to select the booster role.", ephemeral=True)

    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except discord.Forbidden:
        return await interaction.followup.send(
            "I can't fetch the member list. Enable Server Members Intent in the Developer Portal.",
            ephemeral=True,
        )

    current_boosters = {member.id for member in members if member.premium_since is not None}
    previous_boosters = active_booster_ids(guild.id)
    added = 0
    removed = 0
    errors = []

    for member in members:
        active = member.id in current_boosters
        if active:
            record_boost(guild.id, member.id, member.premium_since.isoformat() if member.premium_since else None)
            ok, message = await apply_booster_role(member, True)
            if ok:
                added += 1
            elif message != "Updated.":
                errors.append(f"{member} — {message}")
        elif member.id in previous_boosters:
            end_boost(guild.id, member.id)
            ok, message = await apply_booster_role(member, False)
            if ok:
                removed += 1
            else:
                errors.append(f"{member} — {message}")

    await interaction.followup.send(
        f"**♡ BACKFILL COMPLETE**\n"
        f"Current boosters found: **{len(current_boosters)}**\n"
        f"Booster roles added/already correct: **{added}**\n"
        f"Previously tracked roles removed: **{removed}**\n"
        f"Errors: **{len(errors)}**"
        + (("\n\n" + "\n".join(errors[:5])) if errors else ""),
        ephemeral=True,
    )


@backfill_group.command(name="leak", description="Alias: list the current boosters found by backfill")
@app_commands.checks.has_permissions(manage_guild=True)
async def backfill_leak(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    if guild is None:
        return await interaction.followup.send("Use this command inside BABU.", ephemeral=True)
    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except discord.Forbidden:
        return await interaction.followup.send(
            "Enable Server Members Intent in the Developer Portal so I can scan the member list.",
            ephemeral=True,
        )
    boosters = [member for member in members if member.premium_since is not None]
    names = "\n".join(f"• {member.mention}" for member in boosters[:50]) or "No current boosters found."
    more = f"\n…and {len(boosters) - 50} more." if len(boosters) > 50 else ""
    await interaction.followup.send(
        f"**♡ CURRENT BOOSTER LEAK**\nFound **{len(boosters)}** active boosters:\n{names}{more}",
        ephemeral=True,
    )


@backfill_group.command(name="report", description="Show the number of currently tracked boosters")
@app_commands.checks.has_permissions(manage_guild=True)
async def backfill_report(interaction: discord.Interaction):
    if interaction.guild is None:
        return await interaction.response.send_message("Use this command inside BABU.", ephemeral=True)
    active = db.execute(
        "SELECT COUNT(*) FROM boost_records WHERE guild_id=? AND active=1",
        (interaction.guild.id,),
    ).fetchone()[0]
    total = db.execute(
        "SELECT COUNT(*) FROM boost_records WHERE guild_id=?",
        (interaction.guild.id,),
    ).fetchone()[0]
    await interaction.response.send_message(
        f"**♡ BACKFILL REPORT**\nCurrently tracked: **{active}**\nTotal users recorded: **{total}**",
        ephemeral=True,
    )


bot.tree.add_command(boost_group)


# ---------- Chat feature ----------
# Without a GEMINI_API_KEY, chat is off but everything else still works.
ai = genai.Client() if os.getenv("GEMINI_API_KEY") else None
chat_cooldown = commands.CooldownMapping.from_cooldown(1, 20, commands.BucketType.user)


async def ask_gemini(contents, config):
    for model in CHAT_MODELS:
        try:
            return await ai.aio.models.generate_content(
                model=model, contents=contents, config=config
            )
        except errors.APIError as error:
            print(f"Chat error on {model}: {error.code} {error.status}")
            if error.code not in (404, 429, 500, 503):
                break
    return None


# Replies to pings and her name, and sometimes jumps in on her own.
@bot.listen("on_message")
async def chat_reply(message: discord.Message):
    if message.author.bot:
        return
    if ai is None:
        return
    is_dm = message.guild is None
    name = bot.user.display_name if is_dm else message.guild.me.display_name
    in_chat_channel = message.channel.id == CHAT_CHANNEL_ID
    said_name = name.lower() in message.content.lower()
    spoken_to = is_dm or said_name or bot.user in message.mentions
    if not spoken_to and not (in_chat_channel and random.random() < RANDOM_CHANCE):
        return

    # One reply per user every 20 seconds, to limit spam and cost.
    if chat_cooldown.update_rate_limit(message):
        return

    try:
        async with message.channel.typing():
            history = [m async for m in message.channel.history(limit=10)]
            transcript = "\n".join(
                f"{m.author.display_name}: {m.clean_content}"
                for m in reversed(history)
            )
            response = await ask_gemini(
                contents=f"Recent chat:\n{transcript}\n\n"
                + (f"Reply to {message.author.display_name}'s latest message. "
                   if spoken_to else
                   "Nobody asked you. Jump into the conversation naturally. ")
                + "Only output your message.",
                config=types.GenerateContentConfig(
                    system_instruction=f"You are {name}, a bot in this Discord server. "
                    f"Messages mentioning {name} or @{name} are talking to YOU. "
                    "Answer as yourself using I and me. Never talk about yourself "
                    f"in the third person or tag yourself.\n{PERSONALITY}"
                ),
            )
        if response is None:
            return
        text = (response.text or "").strip()

        reaction = re.search(r"\[react:\s*(.+?)\s*\]", text)
        text = re.sub(r"\[react:.*?\]", "", text).strip()
        text = text.split("\n")[0][:200]  # one short line only

        if reaction:
            try:
                await message.add_reaction(reaction.group(1))
            except discord.HTTPException:
                pass

        if text:
            send = message.reply if spoken_to else message.channel.send
            await send(text[:2000], allowed_mentions=discord.AllowedMentions.none())
    except Exception as error:
        print(f"Chat error: {error}")


# /say lets admins speak through the bot.
@bot.tree.command(name="say", description="Send a message as the bot")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
async def say(interaction: discord.Interaction, text: str):
    await interaction.response.defer(ephemeral=True)
    try:
        await interaction.channel.send(text[:2000], allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send("Sent ♡", ephemeral=True)
    except discord.HTTPException:
        await interaction.followup.send("I couldn't send that here.", ephemeral=True)


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if before.premium_since == after.premium_since:
        return

    if before.premium_since is None and after.premium_since is not None:
        record_boost(after.guild.id, after.id, after.premium_since.isoformat())
        await apply_booster_role(after, True)
        await announce(
            after.guild,
            f"🎀 {after.mention} just boosted BABU! Thank you for supporting the server ♡",
        )
    elif before.premium_since is not None and after.premium_since is None:
        end_boost(after.guild.id, after.id)
        await apply_booster_role(after, False)
        await announce(
            after.guild,
            f"♡ {after.display_name}'s BABU boost has ended. Thank you for supporting us!",
        )


@bot.event
async def on_ready():
    await bot.change_presence(
        status=discord.Status.online,
        activity=discord.Activity(
            type=discord.ActivityType.custom,
            name="custom",
            state="boosting /babu",
            emoji={"name": "🎀"}
        )
    )
    print(f"♡ BABU BOOST MANAGER is online as {bot.user} ♡")


@boost_setup.error
@backfill_preview.error
@backfill_sync.error
@backfill_leak.error
@backfill_report.error
async def admin_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        message = "You need the **Manage Server** permission to use this command."
    else:
        message = f"Something went wrong: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


bot.run(TOKEN)
