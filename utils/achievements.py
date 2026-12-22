"""Game results are scoped to one member in one server."""

import logging

import discord

from .monthly import record_event

log = logging.getLogger(__name__)
BADGES = (
    ("perfect", 1, "🎯 정확도 100%"),
    ("best", 400, "⚡ 분당 400타"),
    ("race", 1, "🏁 타자왕"),
    ("word", 1, "🌱 끝말 고수"),
    ("cup", 1, "🏆 대회 우승"),
    ("quiz", 1, "🎧 음감 천재"),
    ("wins", 10, "👑 10승"),
)


def earned(stats):
    return [label for key, threshold, label in BADGES if stats.get(key, 0) >= threshold]


async def award(bot, guild_id, user_id, mode, speed=0):
    if not guild_id or not user_id:
        return []
    try:
        async with bot.storage.edit_record(f"stats_{guild_id}_{user_id}") as stats:
            before = earned(stats)
            if mode in ("practice", "race"):
                stats["perfect"] = stats.get("perfect", 0) + 1
                stats["best"] = max(stats.get("best", 0), round(speed))
            if mode != "practice":
                stats[mode] = stats.get(mode, 0) + 1
                stats["wins"] = stats.get("wins", 0) + 1
            unlocked = [label for label in earned(stats) if label not in before]
        await record_event(bot.storage, guild_id, user_id, mode, speed=speed)
        return unlocked
    except Exception as exc:
        log.warning("게임 기록 저장 실패 guild=%s error=%s", guild_id, type(exc).__name__)
        return []


def badge_notice(badges):
    return "\n✨ 새 업적  " + " · ".join(badges) if badges else ""


def profile_card(member, stats, color):
    badges = earned(stats)
    embed = discord.Embed(title=f"{member.display_name}  ·  게임 카드", color=color)
    embed.set_author(name=f"🍈 MelonSoda   /   {member.guild.name}")
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.description = (
        f"**{stats.get('wins', 0)}승**   ·   최고 **{stats.get('best', 0)}타/분**   ·   "
        f"완벽한 입력 **{stats.get('perfect', 0)}회**"
    )
    embed.add_field(name="⌨️ 타자 대결", value=f"{stats.get('race', 0)}승")
    embed.add_field(name="🎧 음악 퀴즈", value=f"{stats.get('quiz', 0)}승")
    embed.add_field(name="🌱 끝말잇기", value=f"{stats.get('word', 0)}승 · 대회 {stats.get('cup', 0)}승")
    meter = "▰" * len(badges) + "▱" * (len(BADGES) - len(badges))
    embed.add_field(name=f"업적  {meter}  {len(badges)}/{len(BADGES)}",
                    value="  ·  ".join(badges) or "타자 연습에서 정확도 100%에 도전하세요.", inline=False)
    locked = [label for _, _, label in BADGES if label not in badges]
    embed.set_footer(text=f"다음 도전  ·  {locked[0]}" if locked else "모든 업적 달성!")
    return embed
