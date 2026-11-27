import os
import sqlite3
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = int(os.getenv("GUILD_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "/data/studyrank.db")

if not TOKEN:
    raise RuntimeError("Set DISCORD_TOKEN in the hosting service's environment variables.")

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row

def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        xp INTEGER NOT NULL DEFAULT 0,
        streak INTEGER NOT NULL DEFAULT 0,
        last_daily TEXT
    );
    CREATE TABLE IF NOT EXISTS competitions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        question TEXT NOT NULL,
        channel_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS daily_challenges (
        challenge_date TEXT PRIMARY KEY,
        question TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        competition_id INTEGER,
        challenge_date TEXT,
        user_id INTEGER NOT NULL,
        answer TEXT,
        attachment_url TEXT,
        submitted_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        awarded_xp INTEGER NOT NULL DEFAULT 0
    );
    """)
    db.commit()

def ensure_user(user_id):
    db.execute("INSERT OR IGNORE INTO users(user_id) VALUES (?)", (user_id,))
    db.commit()

def get_xp(user_id):
    ensure_user(user_id)
    return db.execute("SELECT xp FROM users WHERE user_id=?", (user_id,)).fetchone()["xp"]

def level_for(xp):
    # Level 1 starts at 0 XP; each next level costs 100 * current level XP.
    level = 1
    remaining = xp
    while remaining >= 100 * level:
        remaining -= 100 * level
        level += 1
    return level, remaining, 100 * level

def is_moderator(interaction: discord.Interaction):
    return interaction.user.guild_permissions.manage_messages

async def sync_level_roles(member: discord.Member, level: int):
    role_ids = {}
    for threshold in (5, 10, 20, 30, 50):
        raw = os.getenv(f"ROLE_LEVEL_{threshold}_ID", "").strip()
        if raw.isdigit():
            role_ids[threshold] = int(raw)

    # Keep the highest reached level role; remove lower configured level roles.
    for threshold, role_id in role_ids.items():
        role = member.guild.get_role(role_id)
        if role is None:
            continue
        if level >= threshold:
            if role not in member.roles:
                await member.add_roles(role, reason="StudyRank level reward")
        elif role in member.roles:
            await member.remove_roles(role, reason="StudyRank level update")

async def add_xp(guild: discord.Guild, user_id: int, amount: int):
    ensure_user(user_id)
    old_xp = get_xp(user_id)
    new_xp = max(0, old_xp + amount)
    db.execute("UPDATE users SET xp=? WHERE user_id=?", (new_xp, user_id))
    db.commit()
    member = guild.get_member(user_id)
    if member:
        old_level = level_for(old_xp)[0]
        new_level = level_for(new_xp)[0]
        await sync_level_roles(member, new_level)
        if new_level > old_level:
            try:
                await member.send(f"🎉 Congratulations! You reached **Level {new_level}** in StudyRank.")
            except discord.Forbidden:
                pass

def xp_for_place(place):
    return {1: 50, 2: 35, 3: 25}.get(place, 15)

def recalculate_competition_xp(guild, competition_id):
    rows = db.execute(
        """SELECT id, user_id, awarded_xp FROM submissions
           WHERE kind='competition' AND competition_id=? AND status='approved'
           ORDER BY submitted_at ASC, id ASC""",
        (competition_id,)
    ).fetchall()
    changes = []
    for place, row in enumerate(rows, start=1):
        target = xp_for_place(place)
        delta = target - row["awarded_xp"]
        if delta:
            ensure_user(row["user_id"])
            db.execute("UPDATE users SET xp=MAX(0, xp + ?) WHERE user_id=?", (delta, row["user_id"]))
            db.execute("UPDATE submissions SET awarded_xp=? WHERE id=?", (target, row["id"]))
            changes.append((row["user_id"], delta))
    db.commit()
    return changes

intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    init_db()
    try:
        if GUILD_ID:
            guild_obj = discord.Object(id=GUILD_ID)
            bot.tree.copy_global_to(guild=guild_obj)
            synced = await bot.tree.sync(guild=guild_obj)
            print(f"Synced {len(synced)} commands to guild {GUILD_ID}")
        else:
            synced = await bot.tree.sync()
            print(f"Synced {len(synced)} global commands")
    except Exception as exc:
        print(f"Command sync error: {exc}")
    print(f"StudyRank is online as {bot.user}")

@bot.tree.command(name="rank", description="See your StudyRank level and XP")
async def rank(interaction: discord.Interaction):
    xp = get_xp(interaction.user.id)
    level, progress, needed = level_for(xp)
    embed = discord.Embed(title=f"{interaction.user.display_name}'s rank", color=discord.Color.blurple())
    embed.add_field(name="Level", value=str(level))
    embed.add_field(name="Total XP", value=f"{xp:,}")
    embed.add_field(name="Next level", value=f"{progress}/{needed} XP")
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="profile", description="View your study profile")
async def profile(interaction: discord.Interaction):
    ensure_user(interaction.user.id)
    row = db.execute("SELECT * FROM users WHERE user_id=?", (interaction.user.id,)).fetchone()
    xp = row["xp"]
    level, progress, needed = level_for(xp)
    count = db.execute(
        "SELECT COUNT(*) AS n FROM submissions WHERE user_id=? AND status='approved'",
        (interaction.user.id,)
    ).fetchone()["n"]
    embed = discord.Embed(title=f"📘 {interaction.user.display_name}", color=discord.Color.blurple())
    embed.add_field(name="Level", value=str(level))
    embed.add_field(name="XP", value=f"{xp:,}")
    embed.add_field(name="Approved solutions", value=str(count))
    embed.add_field(name="Study streak", value=f"{row['streak']} day(s)")
    embed.add_field(name="Next level progress", value=f"{progress}/{needed} XP", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="leaderboard", description="Show the top 10 students by total XP")
async def leaderboard(interaction: discord.Interaction):
    rows = db.execute("SELECT user_id, xp FROM users ORDER BY xp DESC LIMIT 10").fetchall()
    if not rows:
        return await interaction.response.send_message("No XP has been earned yet. Start a challenge!", ephemeral=True)
    lines = []
    for i, row in enumerate(rows, start=1):
        member = interaction.guild.get_member(row["user_id"]) if interaction.guild else None
        name = member.display_name if member else f"User {row['user_id']}"
        lines.append(f"**{i}. {name}** — {row['xp']:,} XP (Level {level_for(row['xp'])[0]})")
    embed = discord.Embed(title="🏆 StudyRank leaderboard", description="\n".join(lines), color=discord.Color.gold())
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="weekly_leaderboard", description="Show the top students by XP earned in the last 7 days")
async def weekly_leaderboard(interaction: discord.Interaction):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    rows = db.execute(
        """SELECT user_id, SUM(awarded_xp) AS weekly_xp FROM submissions
           WHERE status='approved' AND submitted_at>=? AND awarded_xp>0
           GROUP BY user_id ORDER BY weekly_xp DESC LIMIT 10""",
        (cutoff,)
    ).fetchall()
    if not rows:
        return await interaction.response.send_message("No approved XP submissions in the last 7 days yet.", ephemeral=True)
    lines = []
    for i, row in enumerate(rows, start=1):
        member = interaction.guild.get_member(row["user_id"]) if interaction.guild else None
        name = member.display_name if member else f"User {row['user_id']}"
        lines.append(f"**{i}. {name}** — {row['weekly_xp']:,} XP")
    embed = discord.Embed(title="📅 Weekly StudyRank leaderboard", description="\n".join(lines), color=discord.Color.gold())
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="competition_create", description="Create a question competition (moderators)")
@app_commands.describe(title="Short competition title", question="Question or instructions")
async def competition_create(interaction: discord.Interaction, title: str, question: str):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    cur = db.execute(
        "INSERT INTO competitions(title, question, channel_id, created_at) VALUES (?, ?, ?, ?)",
        (title[:100], question[:1800], interaction.channel_id, datetime.now(timezone.utc).isoformat())
    )
    db.commit()
    comp_id = cur.lastrowid
    embed = discord.Embed(title=f"📚 Competition #{comp_id}: {title}", description=question, color=discord.Color.green())
    embed.add_field(name="How to enter", value="Finish the work on your own copy, then type **DONE** in this channel. The bot records your position; a moderator decides whether and how much XP you receive.", inline=False)
    embed.set_footer(text="A moderator must approve your submission before XP is awarded.")
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="competition_end", description="Close a competition (moderators)")
async def competition_end(interaction: discord.Interaction, competition_id: int):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    cur = db.execute("UPDATE competitions SET active=0 WHERE id=? AND active=1", (competition_id,))
    db.commit()
    await interaction.response.send_message(
        "Competition closed." if cur.rowcount else "That active competition wasn't found.",
        ephemeral=True
    )


@bot.event
async def on_message(message: discord.Message):
    # Ignore bots and messages that are not exactly DONE (case-insensitive).
    if message.author.bot or not message.guild or message.content.strip().upper() != "DONE":
        return

    active = db.execute(
        "SELECT * FROM competitions WHERE channel_id=? AND active=1 ORDER BY id DESC LIMIT 1",
        (message.channel.id,)
    ).fetchone()

    if active:
        existing = db.execute(
            "SELECT id FROM submissions WHERE kind='done' AND competition_id=? AND user_id=?",
            (active["id"], message.author.id)
        ).fetchone()

        if existing:
            await message.reply(
                f"You've already typed DONE for competition #{active['id']} (submission #{existing['id']}).",
                mention_author=False
            )
        else:
            submitted_at = datetime.now(timezone.utc).isoformat()
            cur = db.execute(
                """INSERT INTO submissions(kind, competition_id, user_id, answer, submitted_at)
                   VALUES ('done', ?, ?, 'DONE', ?)""",
                (active["id"], message.author.id, submitted_at)
            )
            db.commit()
            submission_id = cur.lastrowid
            position = db.execute(
                """SELECT COUNT(*) AS n FROM submissions
                   WHERE kind='done' AND competition_id=? AND submitted_at<=?""",
                (active["id"], submitted_at)
            ).fetchone()["n"]
            await message.reply(
                f"⏱️ DONE recorded! Submission **#{submission_id}** · Raw finish position: **#{position}**. "
                "XP is pending moderator decision.",
                mention_author=False
            )

    await bot.process_commands(message)


@bot.tree.command(name="award_done", description="Award any amount of XP to a DONE submission (moderators)")
@app_commands.describe(submission_id="The submission number shown by the bot", amount="XP to award (0 to 10000)", reason="Optional reason")
async def award_done(interaction: discord.Interaction, submission_id: int,
                     amount: app_commands.Range[int, 0, 10000], reason: str = "Moderator decision"):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)

    row = db.execute(
        "SELECT * FROM submissions WHERE id=? AND kind='done'",
        (submission_id,)
    ).fetchone()
    if not row:
        return await interaction.response.send_message("DONE submission not found.", ephemeral=True)
    if row["status"] == "rejected":
        return await interaction.response.send_message("This submission was rejected. It cannot be awarded.", ephemeral=True)
    if row["status"] == "approved":
        return await interaction.response.send_message("This submission has already been awarded.", ephemeral=True)

    db.execute(
        "UPDATE submissions SET status='approved', awarded_xp=? WHERE id=?",
        (amount, submission_id)
    )
    db.commit()
    if amount > 0:
        await add_xp(interaction.guild, row["user_id"], amount)

    member = interaction.guild.get_member(row["user_id"])
    who = member.mention if member else f"User {row['user_id']}"
    await interaction.response.send_message(
        f"✅ {who} received **{amount} XP** for DONE submission **#{submission_id}**. "
        f"Reason: {reason[:250]}"
    )


@bot.tree.command(name="reject_done", description="Reject a DONE submission (moderators)")
@app_commands.describe(submission_id="The submission number", reason="Why it was rejected")
async def reject_done(interaction: discord.Interaction, submission_id: int, reason: str = "No XP awarded"):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)

    row = db.execute(
        "SELECT * FROM submissions WHERE id=? AND kind='done'",
        (submission_id,)
    ).fetchone()
    if not row:
        return await interaction.response.send_message("DONE submission not found.", ephemeral=True)
    if row["status"] == "approved":
        return await interaction.response.send_message("This submission was already approved and awarded.", ephemeral=True)

    db.execute("UPDATE submissions SET status='rejected' WHERE id=?", (submission_id,))
    db.commit()
    await interaction.response.send_message(
        f"❌ DONE submission **#{submission_id}** rejected. Reason: {reason[:250]}"
    )


@bot.tree.command(name="done_status", description="View DONE submissions for a competition")
@app_commands.describe(competition_id="Competition number")
async def done_status(interaction: discord.Interaction, competition_id: int):
    comp = db.execute("SELECT * FROM competitions WHERE id=?", (competition_id,)).fetchone()
    if not comp:
        return await interaction.response.send_message("Competition not found.", ephemeral=True)

    rows = db.execute(
        """SELECT id, user_id, submitted_at, status, awarded_xp FROM submissions
           WHERE kind='done' AND competition_id=?
           ORDER BY submitted_at ASC, id ASC LIMIT 25""",
        (competition_id,)
    ).fetchall()
    if not rows:
        return await interaction.response.send_message("No DONE submissions yet.", ephemeral=True)

    lines = []
    for position, row in enumerate(rows, start=1):
        member = interaction.guild.get_member(row["user_id"]) if interaction.guild else None
        name = member.display_name if member else f"User {row['user_id']}"
        lines.append(
            f"**#{position}** {name} · Submission `{row['id']}` · "
            f"{row['status'].title()} · {row['awarded_xp']} XP"
        )
    embed = discord.Embed(
        title=f"🏁 DONE results — Competition #{competition_id}",
        description="\\n".join(lines),
        color=discord.Color.blurple()
    )
    embed.set_footer(text="Finish order is based on the bot's recorded message timestamps.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="submit", description="Submit your answer to a competition")
@app_commands.describe(competition_id="Competition number", answer="Your written answer or a short explanation", photo="Optional photo of your handwritten working")
async def submit(interaction: discord.Interaction, competition_id: int, answer: str, photo: discord.Attachment = None):
    comp = db.execute("SELECT * FROM competitions WHERE id=? AND active=1", (competition_id,)).fetchone()
    if not comp:
        return await interaction.response.send_message("That competition doesn't exist or is closed.", ephemeral=True)
    existing = db.execute(
        "SELECT id FROM submissions WHERE kind='competition' AND competition_id=? AND user_id=?",
        (competition_id, interaction.user.id)
    ).fetchone()
    if existing:
        return await interaction.response.send_message(f"You already submitted for this competition (submission #{existing['id']}). Ask a moderator if you need a correction.", ephemeral=True)
    cur = db.execute(
        """INSERT INTO submissions(kind, competition_id, user_id, answer, attachment_url, submitted_at)
           VALUES ('competition', ?, ?, ?, ?, ?)""",
        (competition_id, interaction.user.id, answer[:1500], photo.url if photo else None, datetime.now(timezone.utc).isoformat())
    )
    db.commit()
    submission_id = cur.lastrowid
    await interaction.response.send_message(
        f"✅ Submission **#{submission_id}** received. A moderator will review it. No XP is awarded until approval.",
        ephemeral=True
    )
    channel = interaction.guild.get_channel(comp["channel_id"]) if interaction.guild else None
    if channel:
        embed = discord.Embed(title=f"📝 Submission #{submission_id}", description=f"**Competition:** #{competition_id} — {comp['title']}\n**Member:** {interaction.user.mention}\n**Answer:** {answer[:1000]}", color=discord.Color.orange())
        if photo:
            embed.set_image(url=photo.url)
        embed.set_footer(text="Moderator: use /approve or /reject with this submission ID.")
        try:
            await channel.send(embed=embed)
        except discord.Forbidden:
            pass

@bot.tree.command(name="approve", description="Approve a competition submission (moderators)")
async def approve(interaction: discord.Interaction, submission_id: int):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    row = db.execute("SELECT * FROM submissions WHERE id=? AND kind='competition'", (submission_id,)).fetchone()
    if not row:
        return await interaction.response.send_message("Submission not found.", ephemeral=True)
    if row["status"] == "rejected":
        return await interaction.response.send_message("This submission was rejected. It cannot be approved.", ephemeral=True)
    db.execute("UPDATE submissions SET status='approved' WHERE id=?", (submission_id,))
    db.commit()
    changes = recalculate_competition_xp(interaction.guild, row["competition_id"])
    for user_id, delta in changes:
        member = interaction.guild.get_member(user_id)
        if member:
            await sync_level_roles(member, level_for(get_xp(user_id))[0])
    awarded = db.execute("SELECT awarded_xp FROM submissions WHERE id=?", (submission_id,)).fetchone()["awarded_xp"]
    await interaction.response.send_message(f"✅ Submission **#{submission_id}** approved. Its current competition XP award is **{awarded} XP**. Competition points may be recalculated if an earlier pending answer is approved later.")

@bot.tree.command(name="reject", description="Reject a competition submission (moderators)")
async def reject(interaction: discord.Interaction, submission_id: int, reason: str = "Not correct"):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    row = db.execute("SELECT * FROM submissions WHERE id=? AND kind='competition'", (submission_id,)).fetchone()
    if not row:
        return await interaction.response.send_message("Submission not found.", ephemeral=True)
    if row["status"] == "approved":
        return await interaction.response.send_message("This submission is already approved. Contact the server owner to correct an accidental approval.", ephemeral=True)
    db.execute("UPDATE submissions SET status='rejected' WHERE id=?", (submission_id,))
    db.commit()
    await interaction.response.send_message(f"Submission #{submission_id} rejected: {reason[:300]}")

@bot.tree.command(name="daily_set", description="Set today's daily study challenge (moderators)")
async def daily_set(interaction: discord.Interaction, question: str):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    db.execute(
        "INSERT INTO daily_challenges(challenge_date, question) VALUES (?, ?) ON CONFLICT(challenge_date) DO UPDATE SET question=excluded.question",
        (today, question[:1800])
    )
    db.commit()
    await interaction.response.send_message(f"🌞 **Today's Study Challenge**\n{question}\n\nSubmit with `/daily_submit answer:...`. A moderator will review it.")

@bot.tree.command(name="daily", description="View today's daily study challenge")
async def daily(interaction: discord.Interaction):
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    row = db.execute("SELECT question FROM daily_challenges WHERE challenge_date=?", (today,)).fetchone()
    if not row:
        return await interaction.response.send_message("No daily challenge has been posted yet.", ephemeral=True)
    await interaction.response.send_message(f"🌞 **Today's Study Challenge**\n{row['question']}\n\nSubmit using `/daily_submit`.")

@bot.tree.command(name="daily_submit", description="Submit your answer to today's daily challenge")
async def daily_submit(interaction: discord.Interaction, answer: str, photo: discord.Attachment = None):
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    challenge = db.execute("SELECT 1 FROM daily_challenges WHERE challenge_date=?", (today,)).fetchone()
    if not challenge:
        return await interaction.response.send_message("There is no daily challenge today.", ephemeral=True)
    existing = db.execute(
        "SELECT id FROM submissions WHERE kind='daily' AND challenge_date=? AND user_id=?",
        (today, interaction.user.id)
    ).fetchone()
    if existing:
        return await interaction.response.send_message(f"You already submitted today (#{existing['id']}).", ephemeral=True)
    cur = db.execute(
        """INSERT INTO submissions(kind, challenge_date, user_id, answer, attachment_url, submitted_at)
           VALUES ('daily', ?, ?, ?, ?, ?)""",
        (today, interaction.user.id, answer[:1500], photo.url if photo else None, datetime.now(timezone.utc).isoformat())
    )
    db.commit()
    sid = cur.lastrowid
    await interaction.response.send_message(f"✅ Daily answer submitted as **#{sid}**. A moderator must approve it.", ephemeral=True)
    # Notify moderators in the current channel.
    embed = discord.Embed(title=f"Daily answer #{sid}", description=f"**Member:** {interaction.user.mention}\n**Answer:** {answer[:1000]}", color=discord.Color.orange())
    if photo:
        embed.set_image(url=photo.url)
    await interaction.channel.send(embed=embed)

@bot.tree.command(name="daily_approve", description="Approve a daily challenge answer (moderators)")
async def daily_approve(interaction: discord.Interaction, submission_id: int):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    row = db.execute("SELECT * FROM submissions WHERE id=? AND kind='daily'", (submission_id,)).fetchone()
    if not row:
        return await interaction.response.send_message("Daily submission not found.", ephemeral=True)
    if row["status"] == "approved":
        return await interaction.response.send_message("Already approved.", ephemeral=True)
    if row["status"] == "rejected":
        return await interaction.response.send_message("This submission was rejected.", ephemeral=True)
    db.execute("UPDATE submissions SET status='approved', awarded_xp=20 WHERE id=?", (submission_id,))
    ensure_user(row["user_id"])
    user = db.execute("SELECT streak, last_daily FROM users WHERE user_id=?", (row["user_id"],)).fetchone()
    submitted_day = row["challenge_date"]
    previous = date.fromisoformat(user["last_daily"]) if user["last_daily"] else None
    current = date.fromisoformat(submitted_day)
    if previous == current:
        streak = user["streak"]
    elif previous == current - timedelta(days=1):
        streak = user["streak"] + 1
    else:
        streak = 1
    bonus = 50 if streak > 0 and streak % 7 == 0 and previous != current else 0
    db.execute("UPDATE users SET xp=xp+?, streak=?, last_daily=? WHERE user_id=?", (20 + bonus, streak, submitted_day, row["user_id"]))
    db.commit()
    member = interaction.guild.get_member(row["user_id"])
    if member:
        await sync_level_roles(member, level_for(get_xp(row["user_id"]))[0])
    await interaction.response.send_message(f"✅ Daily submission approved. Awarded **{20 + bonus} XP**. Current streak: **{streak} day(s)**.")

@bot.tree.command(name="daily_reject", description="Reject a daily challenge answer (moderators)")
async def daily_reject(interaction: discord.Interaction, submission_id: int, reason: str = "Not correct"):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    row = db.execute("SELECT * FROM submissions WHERE id=? AND kind='daily'", (submission_id,)).fetchone()
    if not row:
        return await interaction.response.send_message("Daily submission not found.", ephemeral=True)
    if row["status"] == "approved":
        return await interaction.response.send_message("Already approved; contact the server owner to correct it.", ephemeral=True)
    db.execute("UPDATE submissions SET status='rejected' WHERE id=?", (submission_id,))
    db.commit()
    await interaction.response.send_message(f"Daily submission #{submission_id} rejected: {reason[:300]}")

@bot.tree.command(name="streak", description="Check your approved daily challenge streak")
async def streak(interaction: discord.Interaction):
    ensure_user(interaction.user.id)
    row = db.execute("SELECT streak, last_daily FROM users WHERE user_id=?", (interaction.user.id,)).fetchone()
    await interaction.response.send_message(f"🔥 Your study streak is **{row['streak']} day(s)**. Last approved daily challenge: **{row['last_daily'] or 'None'}**.", ephemeral=True)

@bot.tree.command(name="award", description="Give a member bonus XP (moderators)")
async def award(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1000], reason: str):
    if not is_moderator(interaction):
        return await interaction.response.send_message("You need Manage Messages permission.", ephemeral=True)
    await add_xp(interaction.guild, member.id, amount)
    await interaction.response.send_message(f"⭐ Awarded **{amount} XP** to {member.mention}. Reason: {reason[:300]}")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    message = "Something went wrong while running that command."
    if isinstance(error, app_commands.MissingPermissions):
        message = "You need Manage Messages permission to use that command."
    else:
        print(f"Command error: {error!r}")
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass

init_db()
bot.run(TOKEN)
