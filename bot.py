import asyncio
import os
import re
import aiohttp
import discord
import time
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
NOTION_TOKEN = os.getenv("NOTION_TOKEN")
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID")
FORUM_CHANNEL_ID = int(os.getenv("FORUM_CHANNEL_ID", "0"))
EVENTS_FORUM_CHANNEL_ID = int(os.getenv("EVENTS_FORUM_CHANNEL_ID", "0"))
STAFF_ROLE_IDS = {int(role_id.strip()) for role_id in os.getenv("STAFF_ROLE_IDS", "").split(",") if role_id.strip()}
APPROVAL_EMOJI = os.getenv("APPROVAL_EMOJI", "✅")
LOGGED_EMOJI = "📝"  # Bot adds this after syncing to prevent duplicates

# --- Timezone to Region Mapping ---
REGION_MAP = {
    "NA": [
        "est", "edt", "cst", "cdt", "mst", "mdt", "pst", "pdt", "akst", "akdt", "hst",
        "ast", "nst", "ndt", "na", "us", "usa", "canada", "mexico", "eastern", "central",
        "mountain", "pacific", "utc-4", "utc-5", "utc-6", "utc-7", "utc-8", "utc-9", "utc-10",
        "gmt-4", "gmt-5", "gmt-6", "gmt-7", "gmt-8", "gmt-9", "gmt-10",
    ],
    "EU/MENA": [
        "gmt", "utc", "bst", "wet", "west", "cet", "cest", "eet", "eest", "msk", "trt",
        "gst", "ist", "eat", "cat", "wat", "sast", "eu", "europe", "uk", "mena", "middle east",
        "utc+0", "utc+1", "utc+2", "utc+3", "utc+4", "gmt+0", "gmt+1", "gmt+2", "gmt+3", "gmt+4",
    ],
    "SA": [
        "brt", "brst", "art", "clt", "clst", "cot", "pet", "vet", "uyt", "pyt", "bot",
        "sa", "south america", "brazil", "argentina", "chile", "colombia", "peru",
        "utc-3", "gmt-3",
    ],
    "APAC": [
        "aest", "aedt", "acst", "acdt", "awst", "nzst", "nzdt", "jst", "kst", "sgt", "hkt",
        "pht", "wib", "wita", "wit", "ict", "ist", "pkt", "apac", "asia", "oceania", "oce",
        "australia", "aus", "nz", "japan", "korea", "singapore", "philippines",
        "utc+5", "utc+6", "utc+7", "utc+8", "utc+9", "utc+10", "utc+11", "utc+12", "utc+13",
        "gmt+5", "gmt+6", "gmt+7", "gmt+8", "gmt+9", "gmt+10", "gmt+11", "gmt+12", "gmt+13",
    ],
}


def detect_region(tz_text: str) -> str | None:
    if not tz_text:
        return None
    cleaned = tz_text.lower().strip()
    # Normalize spaces around +/- (e.g. "UTC - 5" -> "utc-5")
    cleaned_compact = re.sub(r"\s*([+-])\s*", r"\1", cleaned)

    for region, keywords in REGION_MAP.items():
        for kw in keywords:
            # Match whole word or exact offset
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", cleaned_compact):
                return region
    return None


def parse_enlistment(content: str) -> dict:
    """Extracts fields from the enlistment template (handles code blocks, bullets, quotes, and spacing)."""
    cleaned = content.replace("`", "")

    def extract(label_pattern: str) -> str:
        pattern = rf"(?im)^\s*[-*•>]?\s*\*?\*?{label_pattern}\*?\*?\s*:\s*\*?\*?\s*(.+?)\s*$"
        match = re.search(pattern, cleaned)
        return match.group(1).strip(" *") if match else ""

    return {
        "roblox_username": extract(r"Roblox\s*Username"),
        "roblox_id": extract(r"Roblox\s*ID"),
        "lore_name": extract(r"Lore\s*Name"),
        "timezone": extract(r"Time\s*zone"),
    }



async def add_to_notion(data: dict, discord_username: str, region: str | None) -> tuple[bool, str]:
    url = "https://api.notion.com/v1/pages"
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    properties = {
        "Roblox Username": {
            "title": [{"text": {"content": data["roblox_username"] or "Unknown"}}]
        },
        "Discord Username": {
            "rich_text": [{"text": {"content": discord_username}}]
        },
        "ID": {
            "rich_text": [{"text": {"content": data["roblox_id"]}}]
        },
        "Lore Name": {
            "rich_text": [{"text": {"content": data["lore_name"]}}]
        },
        "Rank": {
            "select": {"name": "Levy"}
        },
        "Command Level": {
            "select": {"name": "LR"}
        },
    }

    if region:
        properties["Region"] = {"select": {"name": region}}

    payload = {
        "parent": {"database_id": NOTION_DATABASE_ID},
        "properties": properties,
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as resp:
            if resp.status == 200:
                return True, ""
            error_text = await resp.text()
            return False, f"HTTP {resp.status}: {error_text}"

async def get_user_points(discord_username: str) -> dict | None:
    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }
    payload = {
        "filter": {
            "property": "Discord Username",
            "rich_text": {
                "equals": discord_username
            }
        }
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as resp:
            if resp.status != 200:
                print(f"Notion Query Error: HTTP {resp.status}: {await resp.text()}")
                return None
            data = await resp.json()

        results = data.get("results", [])
        if not results:
            return None

        props = results[0].get("properties", {})

        def get_number(name: str) -> int | float:
            val = props.get(name, {}).get("number")
            return val if val is not None else 0

        def get_formula(name: str):
            formula = props.get(name, {}).get("formula", {})
            f_type = formula.get("type")
            val = formula.get(f_type) if f_type else None
            return val if val is not None else 0

        return {
            "low": get_number("Low Priority"),
            "medium": get_number("Medium Priority"),
            "high": get_number("High Priority"),
            "bonus": get_number("Bonus Points"),
            "rank_points": get_formula("Rank Points"),
        }

async def get_user_info(discord_username: str) -> dict | None:
    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }
    payload = {
        "filter": {
            "property": "Discord Username",
            "rich_text": {
                "equals": discord_username
            }
        }
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as resp:
            if resp.status != 200:
                print(f"Notion Query Error: HTTP {resp.status}: {await resp.text()}")
                return None
            data = await resp.json()

    results = data.get("results", [])
    if not results:
        return None

    props = results[0].get("properties", {})

    def get_select(name: str) -> str:
        sel = props.get(name, {}).get("select")
        return sel.get("name", "None") if sel else "None"

    def get_text(name: str) -> str:
        rich_text = props.get(name, {}).get("rich_text", [])
        text = "".join(part.get("plain_text", "") for part in rich_text).strip()
        return text if text else "None"

    return {
        "rank": get_select("Rank"),
        "unit": get_select("Unit"),
        "role": get_select("Role"),
        "lore_name": get_text("Lore Name"),
    }

def detect_priority(title: str, content: str) -> str | None:
    """Checks the thread title first, then the message body, for a priority level."""
    patterns = [
        (r"\bhigh\s*prio(?:rity)?\b", "High Priority"),
        (r"\bmed(?:ium)?\s*prio(?:rity)?\b", "Medium Priority"),
        (r"\blow\s*prio(?:rity)?\b", "Low Priority"),
    ]
    for text in (title, content):
        for pattern, column_name in patterns:
            if re.search(pattern, text, re.IGNORECASE):
                return column_name
    return None


async def increment_user_priority_point(
    session: aiohttp.ClientSession, discord_username: str, priority_column: str, amount: int = 1
) -> tuple[bool, str]:
    """Finds a user's Notion page by Discord Username and adds +1 to the given priority column."""
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    # 1. Look up the user's page
    query_url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    query_payload = {
        "filter": {
            "property": "Discord Username",
            "rich_text": {"equals": discord_username},
        }
    }
    async with session.post(query_url, headers=headers, json=query_payload) as resp:
        if resp.status != 200:
            return False, f"Query error (HTTP {resp.status})"
        data = await resp.json()

    results = data.get("results", [])
    if not results:
        return False, "Not found in ORBAT"

    page = results[0]
    page_id = page["id"]
    current_val = page.get("properties", {}).get(priority_column, {}).get("number")
    new_val = (current_val if current_val is not None else 0) + amount

    # 2. Update the page with +1
    patch_url = f"https://api.notion.com/v1/pages/{page_id}"
    patch_payload = {
        "properties": {
            priority_column: {"number": new_val}
        }
    }
    async with session.patch(patch_url, headers=headers, json=patch_payload) as resp:
        if resp.status == 200:
            return True, str(new_val)
        return False, f"Update error (HTTP {resp.status})"

async def update_user_lore_name(
        session: aiohttp.ClientSession, discord_username: str, new_name: str
) -> tuple[bool, str]:
    """Finds a user's Notion page by Discord Username and updates their Lore Name."""
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    # 1. Look up the user's page
    query_url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    query_payload = {
        "filter": {
            "property": "Discord Username",
            "rich_text": {"equals": discord_username},
        }
    }
    async with session.post(query_url, headers=headers, json=query_payload) as resp:
        if resp.status != 200:
            return False, f"Query error (HTTP {resp.status})"
        data = await resp.json()

    results = data.get("results", [])
    if not results:
        return False, "Not found in ORBAT"

    page_id = results[0]["id"]

    # 2. Update the Lore Name property
    patch_url = f"https://api.notion.com/v1/pages/{page_id}"
    patch_payload = {
        "properties": {
            "Lore Name": {
                "rich_text": [{"text": {"content": new_name}}]
            }
        }
    }
    async with session.patch(patch_url, headers=headers, json=patch_payload) as resp:
        if resp.status == 200:
            return True, new_name
        return False, f"Update error (HTTP {resp.status})"

_rank_cache: dict = {"options": [], "expires_at": 0.0}

async def get_rank_options() -> list[str]:
    """Fetches the 'Rank' select options from the Notion database (cached for 5 minutes)."""
    now = time.time()
    if _rank_cache["options"] and now < _rank_cache["expires_at"]:
        return _rank_cache["options"]

    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}"
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Notion-Version": "2022-06-28",
    }

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                print(f"Nothion Schema Error: HTTP {resp.status}: {await resp.text()}")
                return _rank_cache["options"]
            data = await resp.json()

        options = [
            opt["name"]
            for opt in data.get("properties", {})
            .get("Rank", {})
            .get("select", {})
            .get("options", [])
            if "name" in opt
        ]
        _rank_cache["options"] = options
        _rank_cache["expires_at"] = now + 300  # Cache for 5 minutes
        return options

async def update_user_rank(
        session: aiohttp.ClientSession, discord_username: str, new_rank: str
) -> tuple[bool, str]:
    """Finds a user's Notion page by Discord Username and updates their Rank selected option."""
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28"
    }

    # 1. Look up the user's page
    query_url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    query_payload = {
        "filter": {
            "property": "Discord Username",
            "rich_text": {"equals": discord_username},
        }
    }
    async with session.post(query_url, headers=headers, json=query_payload) as resp:
        if resp.status != 200:
            return False, f"Query error (HTTP {resp.status})"
        data = await resp.json()

    results = data.get("results", [])
    if not results:
        return False, "Not found in ORBAT"

    page_id = results[0]["id"]

    # 2. Update the Rank select property
    patch_url = f"https://api.notion.com/v1/pages/{page_id}"
    patch_payload = {
        "properties": {
            "Rank": {"select": {"name": new_rank}}
        }
    }
    async with session.patch(patch_url, headers=headers, json=patch_payload) as resp:
        if resp.status == 200:
            return True, new_rank
        return False, f"Update error (HTTP {resp.status})"

# --- Discord Bot Setup ---
intents = discord.Intents.default()
intents.message_content = True
intents.reactions = True

bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)


@bot.event
async def on_ready():
    await tree.sync()
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print("Slash commands synced. Listening for enlistment approvals...")


RANK_THRESHOLDS = [
    (6, "Troutman"),
    (15, "Footman"),
    (22, "Veteran Footman"),
]


def get_next_rank_info(rank_points: int | float) -> str:
    for threshold, rank_name in RANK_THRESHOLDS:
        if rank_points < threshold:
            needed = round(threshold - rank_points, 2)
            pts_label = "point" if needed == 1 else "points"
            return f"**{needed:g}** {pts_label} away from **{rank_name}**"
    return "Max rank reached (**Veteran Footman**)"

#Points Command
@tree.command(name="points", description="Check your current ORBAT points")
async def points_command(interaction: discord.Interaction):
    # Defer so Discord doesn't time out while waiting for Notion
    await interaction.response.defer()

    discord_username = interaction.user.name
    stats = await get_user_points(discord_username)

    if not stats:
        await interaction.followup.send(
            f"❌ Couldn't find an ORBAT entry matching your Discord username (`{discord_username}`)."
        )
        return

    embed = discord.Embed(
        title=f"ORBAT Points — {interaction.user.display_name}",
        color=discord.Color.blue()
    )
    embed.add_field(name="Low Priority", value=str(stats["low"]), inline=True)
    embed.add_field(name="Medium Priority", value=str(stats["medium"]), inline=True)
    embed.add_field(name="High Priority", value=str(stats["high"]), inline=True)
    embed.add_field(name="Bonus Points", value=str(stats["bonus"]), inline=False)
    embed.add_field(name="Rank Points", value=f"**{stats['rank_points']}**", inline=False)
    embed.add_field(name="Next Rank", value=get_next_rank_info(stats["rank_points"]), inline=False)

    await interaction.followup.send(embed=embed)

#Info Command
@tree.command(name="info", description="Check your current ORBAT rank, unit, role, and lore name")
async def info_command(interaction: discord.Interaction):
    await interaction.response.defer()

    discord_username = interaction.user.name
    info = await get_user_info(discord_username)

    if not info:
        await interaction.followup.send(
            f"❌ Couldn't find an ORBAT entry matching your Discord username (`{discord_username}`)."
        )
        return

    embed = discord.Embed(
        title=f"ORBAT Profile — {interaction.user.display_name}",
        color=discord.Color.blue()
    )
    embed.add_field(name="Lore Name", value=info["lore_name"], inline=False)
    embed.add_field(name="Rank", value=info["rank"], inline=True)
    embed.add_field(name="Unit", value=info["unit"], inline=True)
    embed.add_field(name="Role", value=info["role"], inline=True)

    await interaction.followup.send(embed=embed)

#Add Points Command
@tree.command(name="addpoints", description="Add priority points to a member's ORBAT entry")
@app_commands.describe(
    member="The discord member to add points to",
    priority="The priority category to add points to",
    amount="Number of points to add (use a negative number to subtract)",
)
@app_commands.choices(priority=[
    app_commands.Choice(name="Low Priority", value="Low Priority"),
    app_commands.Choice(name="Medium Priority", value="Medium Priority"),
    app_commands.Choice(name="High Priority", value="High Priority"),
])
async def addpoints_command(
    interaction: discord.Interaction,
    member: discord.Member,
    priority: app_commands.Choice[str],
    amount: int
):
    # Restrict to Staff Roles
    if not isinstance(interaction.user, discord.Member) or not any(role.id in STAFF_ROLE_IDS for role in interaction.user.roles):
        await interaction.response.send_message(
            "❌ You do not have permission to use this command.",
            ephemeral=True
        )
        return
    await interaction.response.defer()

    async with aiohttp.ClientSession() as session:
        ok, result = await increment_user_priority_point(session, member.name, priority.value, amount)
        if ok:
            sign = "+" if amount > 0 else ""
            await interaction.followup.send(
                f"✅ Updated **{member.display_name}** (`{member.name}`): "
                f"**{sign}{amount}** to **{priority.value}** (now **{result}**)."
            )
        else:
            await interaction.followup.send(
                f"❌ Failed to update `**{member.name}**`: {result}"
            )

#Setname Command
@tree.command(name="setname", description="Update a member's Lore Name in the ORBAT")
@app_commands.describe(
    member="The Discord member whose Lore Name you want to change",
    new_name="The new Lore Name (e.g., Forename Surname)",
)
async def setname_command(
    interaction: discord.Interaction,
    member: discord.Member,
    name: str,
):
    # Restrict to Staff Roles
    if not isinstance(interaction.user, discord.Member) or not any(role.id in STAFF_ROLE_IDS for role in interaction.user.roles):
        await interaction.response.send_message(
            "❌ You do not have permission to use this command.",
            ephemeral=True
        )
        return
    await interaction.response.defer()

    async with aiohttp.ClientSession() as session:
        ok, result = await update_user_lore_name(session, member.name, name)
        if ok:
            await interaction.followup.send(
                f"✅ Updated **{member.display_name}** (`{member.name}`) Lore Name to **{result}**."
            )
        else:
            await interaction.followup.send(
                f"❌ Failed to update `**{member.name}**`: {result}"
            )

async def rank_autocomplete(
        interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    ranks = await get_rank_options()
    return [
        app_commands.Choice(name=r, value=r)
        for r in ranks
        if current.lower() in r.lower()
    ][:25] # Discord only allows up to 25 autocomplete choices

@tree.command(name="setrank", description="Update a member's Rank in the ORBAT")
@app_commands.describe(
    member="The Discord member whose Rank you want to change",
    rank="Choose a Rank from the Notion ORBAT list",
)
@app_commands.autocomplete(rank=rank_autocomplete)
async def setrank_command(
    interaction: discord.Interaction,
    member: discord.Member,
    rank: str,
):
    # Restrict to Staff Roles
    if not isinstance(interaction.user, discord.Member) or not any(role.id in STAFF_ROLE_IDS for role in interaction.user.roles):
        await interaction.response.send_message(
            "❌ You do not have permission to use this command.",
            ephemeral=True
        )
        return
    
    await interaction.response.defer()

    # Validate against Notion's list so typos don't create new ranks
    valid_ranks = await get_rank_options()
    if valid_ranks and rank not in valid_ranks:
        await interaction.followup.send(
            f"❌ `{rank}` is not a valid rank. Please choose a rank from the Notion ORBAT list."
        )
        return

    async with aiohttp.ClientSession() as session:
        ok, result = await update_user_rank(session, member.name, rank)
        if ok:
            await interaction.followup.send(
                f"✅ Updated **{member.display_name}** (`{member.name}`) Rank to **{result}**."
            )
        else:
            await interaction.followup.send(
                f"❌ Failed to update `**{member.name}**`: {result}"
            )

@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    print(f"[DEBUG] Reaction detected: {payload.emoji} | Expected: {APPROVAL_EMOJI}")

    if payload.user_id == bot.user.id:
        return
    if str(payload.emoji) != APPROVAL_EMOJI:
        print("[DEBUG] Stopped: Emoji did not match.")
        return

    member = payload.member
    user_role_ids = [r.id for r in member.roles] if member else []
    print(f"[DEBUG] Allowed roles: {STAFF_ROLE_IDS} | User roles: {user_role_ids}")
    if not member or not any(role.id in STAFF_ROLE_IDS for role in member.roles):
        print("[DEBUG] Stopped: User does not have an allowed role.")
        return

    channel = bot.get_channel(payload.channel_id) or await bot.fetch_channel(payload.channel_id)
    print(f"[DEBUG] Channel type: {type(channel).__name__} | Parent ID: {getattr(channel, 'parent_id', None)} | Expected Forum ID: {FORUM_CHANNEL_ID}")
    if not isinstance(channel, discord.Thread):
        return
    if channel.parent_id not in (FORUM_CHANNEL_ID, EVENTS_FORUM_CHANNEL_ID):
        return
    if channel.flags.pinned or payload.message_id != channel.id:
        return

    message = await channel.fetch_message(payload.message_id)

    # Prevent duplicate logging
    for reaction in message.reactions:
        if str(reaction.emoji) == LOGGED_EMOJI and reaction.me:
            return

    # --- WORKFLOW 1: ENLISTMENTS FORUM ---
    if channel.parent_id == FORUM_CHANNEL_ID:
        data = parse_enlistment(message.content)
        if not data["roblox_username"]:
            await channel.send("⚠️ Couldn't find `Roblox Username:` in this post. Please check the formatting and try again.")
            return

        region = detect_region(data["timezone"])
        discord_username = message.author.name
        success, error = await add_to_notion(data, discord_username, region)

        if success:
            await message.add_reaction(LOGGED_EMOJI)
            region_note = region if region else f"*(Not set — couldn't match `{data['timezone']}`)*"
            await channel.send(
                f"✅ **Added to Notion ORBAT:**\n"
                f"- **Roblox Username:** {data['roblox_username']}\n"
                f"- **Discord Username:** {discord_username}\n"
                f"- **ID:** {data['roblox_id'] or '*(blank)*'}\n"
                f"- **Lore Name:** {data['lore_name'] or '*(blank)*'}\n"
                f"- **Rank / Command Level:** Levy / LR\n"
                f"- **Region:** {region_note}"
            )
        else:
            await channel.send("❌ **Failed to add to Notion.** Check the bot console for details.")
            print(f"Notion API Error: {error}")

    # --- WORKFLOW 2: EVENTS FORUM ---
    elif channel.parent_id == EVENTS_FORUM_CHANNEL_ID:
        priority_col = detect_priority(channel.name, message.content)
        if not priority_col:
            await channel.send("⚠️ Couldn't find `Low Priority`, `Medium Priority`, or `High Priority` in the post title or message.")
            return

        # Deduplicate mentioned users and ignore bots
        mentioned_users = list({u.id: u for u in message.mentions if not u.bot}.values())
        if not mentioned_users:
            await channel.send("⚠️ No users were `@` mentioned in this event post.")
            return

        updated = []
        failed = []

        async with aiohttp.ClientSession() as session:
            for user in mentioned_users:
                ok, result = await increment_user_priority_point(session, user.name, priority_col)
                if ok:
                    updated.append(f"`{user.name}` (now **{result}**)")
                else:
                    failed.append(f"`{user.name}` — {result}")
                await asyncio.sleep(0.35)  # Stay safely under Notion's rate limit

        await message.add_reaction(LOGGED_EMOJI)

        lines = [f"✅ **Event Points Logged (+1 {priority_col})**"]
        if updated:
            lines.append(f"**Updated ({len(updated)}):** " + ", ".join(updated))
        if failed:
            lines.append(f"**Skipped ({len(failed)}):** " + ", ".join(failed))

        await channel.send("\n".join(lines))


bot.run(DISCORD_TOKEN)
