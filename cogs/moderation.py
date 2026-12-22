"""ㅁ타임아웃 / ㅁ타임아웃해제 (디스코드 기본 타임아웃 기능 사용 → 시간이 지나면 디스코드가 자동 해제)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

MAX_TIMEOUT = timedelta(days=28)  # 디스코드 제한
UNITS = {
    "초": 1, "s": 1, "sec": 1,
    "분": 60, "m": 60, "min": 60,
    "시간": 3600, "h": 3600, "hr": 3600,
    "일": 86400, "d": 86400, "day": 86400,
}
TOKEN_RE = re.compile(r"(\d+)\s*(초|분|시간|일|sec|min|hr|day|s|m|h|d)", re.IGNORECASE)


def parse_duration(text: str) -> timedelta | None:
    """'30초', '10분', '2시간', '3일', '1시간30분', '1h30m' → timedelta. 형식이 틀리면 None."""
    compact = text.replace(" ", "").lower()
    if not compact:
        return None
    total, pos = 0, 0
    for m in TOKEN_RE.finditer(compact):
        if m.start() != pos:
            return None
        total += int(m.group(1)) * UNITS[m.group(2)]
        pos = m.end()
    if pos != len(compact) or total <= 0:
        return None
    return timedelta(seconds=total)


KST = timezone(timedelta(hours=9))
UNTIL_RE = re.compile(
    r"^(오전|오후)?(\d{1,2})(?:시|:)(?:(\d{1,2})(?:분|:)?)?(?:(\d{1,2})초?)?까지$"
)


def parse_until(text: str, now: datetime | None = None) -> timedelta | None:
    """'15시30분20초까지', '15시까지', '오후 3시 30분까지', '15:30까지' → 지금부터 그 시각(한국시간)까지 남은 시간.
    이미 지난 시각이면 내일 그 시각."""
    m = UNTIL_RE.match(text.replace(" ", ""))
    if not m:
        return None
    ampm, h, mi, s = m.group(1), int(m.group(2)), int(m.group(3) or 0), int(m.group(4) or 0)
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm == "오후" else 0)
    if h == 24 and mi == 0 and s == 0:
        h = 0
    if h > 23 or mi > 59 or s > 59:
        return None
    now = (now or datetime.now(KST)).astimezone(KST)
    target = now.replace(hour=h, minute=mi, second=s, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target - now


def format_duration(td: timedelta) -> str:
    secs = int(td.total_seconds())
    parts = []
    for label, size in (("일", 86400), ("시간", 3600), ("분", 60), ("초", 1)):
        if secs >= size:
            parts.append(f"{secs // size}{label}")
            secs %= size
    return " ".join(parts)


class DurationConverter(commands.Converter):
    async def convert(self, ctx: commands.Context, argument: str) -> timedelta:
        td = parse_duration(argument)
        if td is None:
            raise commands.BadArgument("시간 형식은 `30초` `10분` `2시간` `3일` `1시간30분` 처럼 입력해 주세요.")
        if td > MAX_TIMEOUT:
            raise commands.BadArgument("타임아웃은 최대 28일까지 가능해요.")
        return td


USAGE = (
    "사용법: `ㅁ탐아 @유저 10분 [사유]` 또는 `ㅁ탐아 @유저 15시 30분까지 [사유]`\n"
    "(닉네임에 띄어쓰기가 있어도 돼요: `ㅁ탐아 ts pig 47초`)"
)


async def resolve_member(ctx: commands.Context, text: str) -> discord.Member | None:
    """멘션/ID/이름/닉네임(띄어쓰기 포함, 대소문자 무시)으로 멤버 찾기."""
    text = text.strip().strip('"').strip()
    if not text:
        return None
    try:
        return await commands.MemberConverter().convert(ctx, text)
    except commands.BadArgument:
        pass
    low = text.lower()
    matches = [
        m for m in ctx.guild.members
        if low in {(m.nick or "").lower(), (m.global_name or "").lower(), m.name.lower(), m.display_name.lower()}
    ]
    return matches[0] if len(matches) == 1 else None


class Moderation(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _parse_timeout_args(
        self, ctx: commands.Context, args: str
    ) -> tuple[discord.Member, timedelta, str | None]:
        """'<멤버(띄어쓰기 가능)> <시간> [사유]' 해석. 시간처럼 보이는 첫 위치에서 멤버를 찾는다."""
        tokens = args.split()
        for i in range(1, len(tokens)):
            # 'n시 n분 n초까지' 형식: '까지'로 끝나는 토큰까지 합쳐서 시각으로 해석
            for j in range(i + 1, min(i + 5, len(tokens)) + 1):
                if not tokens[j - 1].endswith("까지"):
                    continue
                until = parse_until("".join(tokens[i:j]))
                if until is None:
                    break
                member = await resolve_member(ctx, " ".join(tokens[:i]))
                if member is not None:
                    return member, until, " ".join(tokens[j:]) or None
                break
            if parse_duration(tokens[i]) is None:
                continue
            member = await resolve_member(ctx, " ".join(tokens[:i]))
            if member is None:
                continue
            j = i
            while j < len(tokens) and parse_duration(tokens[j]) is not None:
                j += 1  # '1시간 30분' 처럼 띄어 쓴 시간도 합침
            duration = parse_duration("".join(tokens[i:j]))
            if duration > MAX_TIMEOUT:
                raise commands.BadArgument("타임아웃은 최대 28일까지 가능해요.")
            return member, duration, " ".join(tokens[j:]) or None
        if any(t.endswith("까지") for t in tokens[1:]) and not any(parse_duration(t) for t in tokens[1:]):
            raise commands.BadArgument(f"시각 형식이 올바르지 않아요. `15시 30분까지` `오후 3시까지` `15:30까지` 처럼 입력해 주세요.\n{USAGE}")
        if not any(parse_duration(t) or t.endswith("까지") for t in tokens[1:]):
            raise commands.BadArgument(f"시간을 찾지 못했어요. `30초` `10분` `2시간` `3일` 처럼 입력해 주세요.\n{USAGE}")
        raise commands.BadArgument(f"해당 멤버를 찾을 수 없어요. 멘션(@)으로 지정하면 가장 정확해요.\n{USAGE}")

    def _check_target(self, ctx: commands.Context, member: discord.Member) -> str | None:
        me = ctx.guild.me
        if member == ctx.author:
            return "자기 자신은 타임아웃할 수 없어요."
        if member == me:
            return "저는 타임아웃할 수 없어요. 🍞"
        if member == ctx.guild.owner or member.guild_permissions.administrator:
            return "서버 주인이나 관리자는 타임아웃할 수 없어요."
        if ctx.author != ctx.guild.owner and member.top_role >= ctx.author.top_role:
            return "나보다 역할이 같거나 높은 멤버는 타임아웃할 수 없어요."
        if member.top_role >= me.top_role:
            return "봇 역할이 대상보다 낮아요. 서버 설정에서 봇 역할을 더 위로 올려주세요."
        return None

    @commands.hybrid_command(name="타임아웃", description="멤버에게 일정 시간 타임아웃을 적용해요", aliases=["탐아", "timeout", "뮤트"])
    @discord.app_commands.describe(args="@멤버 시간 [사유] (예시: @멤버 10분 도배)")
    @discord.app_commands.default_permissions(moderate_members=True)
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    @commands.bot_has_guild_permissions(moderate_members=True)
    async def timeout(self, ctx: commands.Context, *, args: str = ""):
        """ㅁ타임아웃 @유저 10분 [사유]"""
        await ctx.defer()
        member, duration, reason = await self._parse_timeout_args(ctx, args)
        if err := self._check_target(ctx, member):
            await ctx.reply(f"❌ {err}", mention_author=False)
            return
        audit_reason = f"{ctx.author} : {reason or '사유 없음'}"
        await member.timeout(duration, reason=audit_reason)
        until = discord.utils.utcnow() + duration
        msg = (
            f"⏱️ {member.mention}님을 **{format_duration(duration)}** 동안 타임아웃했어요.\n"
            f"해제 예정: {discord.utils.format_dt(until, 'F')} ({discord.utils.format_dt(until, 'R')})"
        )
        if reason:
            msg += f"\n사유: {reason}"
        await ctx.reply(msg, mention_author=False, allowed_mentions=discord.AllowedMentions(users=False))

    @commands.hybrid_command(name="타임아웃해제", description="멤버의 타임아웃을 해제해요", aliases=["탐아해제", "untimeout", "언뮤트"])
    @discord.app_commands.describe(args="@멤버 [사유]")
    @discord.app_commands.default_permissions(moderate_members=True)
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    @commands.bot_has_guild_permissions(moderate_members=True)
    async def untimeout(self, ctx: commands.Context, *, args: str = ""):
        """ㅁ타임아웃해제 @유저 [사유]"""
        await ctx.defer()
        tokens = args.split()
        member, reason = None, None
        for i in range(len(tokens), 0, -1):  # 가장 긴 이름부터 시도, 나머지는 사유
            member = await resolve_member(ctx, " ".join(tokens[:i]))
            if member:
                reason = " ".join(tokens[i:]) or None
                break
        if member is None:
            raise commands.BadArgument("해당 멤버를 찾을 수 없어요. 사용법: `ㅁ탐아해제 @유저` 또는 `ㅁ탐아해제 닉네임`")
        if not member.is_timed_out():
            await ctx.reply(f"ℹ️ {member.display_name}님은 타임아웃 상태가 아니에요.", mention_author=False)
            return
        if member.top_role >= ctx.guild.me.top_role:
            await ctx.reply("❌ 봇 역할이 대상보다 낮아서 해제할 수 없어요.", mention_author=False)
            return
        await member.timeout(None, reason=f"{ctx.author} : {reason or '수동 해제'}")
        await ctx.reply(
            f"✅ {member.mention}님의 타임아웃을 해제했어요.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions(users=False),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Moderation(bot))
