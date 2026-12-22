"""ㅁ역할메뉴 : 드롭다운(셀렉트 메뉴)으로 역할을 고르는 메시지 생성.

메뉴에 들어간 역할 목록은 메시지의 셀렉트 메뉴 옵션 자체에 들어 있어서
DB 없이도 봇이 재시작된 뒤에 계속 동작합니다.
"""

from __future__ import annotations

from typing import Literal, Optional

import discord
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footer

PREFIX_ID = "ft_rolemenu"
CLEAR_VALUE = "__clear__"
MAX_ROLES = 24  # 셀렉트 옵션 최대 25개 - '선택 해제' 1개


class RoleMenu(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ---------- 메뉴 생성 ----------

    @commands.hybrid_command(name="역할메뉴", description="역할을 선택할 수 있는 메뉴를 만들어요", aliases=["rolemenu"])
    @discord.app_commands.describe(roles="공백으로 구분한 역할 멘션 또는 ID", mode="선택 방식", title="메뉴 제목")
    @discord.app_commands.default_permissions(manage_roles=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def create_menu(
        self,
        ctx: commands.Context,
        mode: Optional[Literal["단일", "다중"]] = None,
        roles: commands.Greedy[discord.Role] = None,
        *,
        title: str | None = None,
    ):
        """ㅁ역할메뉴 [단일|다중] @역할1 @역할2 ... [제목]"""
        if not roles:
            await ctx.reply(
                "사용법: `ㅁ역할메뉴 [단일|다중] @역할1 @역할2 ... [제목]`\n"
                "• `단일`(기본): 한 개만 가질 수 있음 · `다중`: 여러 개 선택 가능\n"
                "예) `ㅁ역할메뉴 단일 @빨강 @파랑 @초록 색깔 역할`",
                mention_author=False,
            )
            return

        roles = list(dict.fromkeys(roles))  # 중복 제거, 순서 유지
        if len(roles) > MAX_ROLES:
            await ctx.reply(f"❌ 역할은 최대 {MAX_ROLES}개까지 넣을 수 있어요.", mention_author=False)
            return

        me = ctx.guild.me
        for role in roles:
            if role.is_default() or role.managed:
                await ctx.reply(f"❌ {role.mention} 은(는) 메뉴에 넣을 수 없는 역할이에요.", mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
                return
            if role >= me.top_role:
                await ctx.reply(f"❌ {role.mention} 이(가) 봇 역할보다 높아요. 봇 역할을 더 위로 올려주세요.",
                                mention_author=False, allowed_mentions=discord.AllowedMentions.none())
                return
            if ctx.author != ctx.guild.owner and role >= ctx.author.top_role:
                await ctx.reply(f"❌ {role.mention} 은(는) 내 역할보다 높거나 같아서 메뉴에 넣을 수 없어요.",
                                mention_author=False, allowed_mentions=discord.AllowedMentions.none())
                return

        single = mode != "다중"
        desc = "셀렉트 메뉴에서 원하는 역할을 추가하세요\n" + (
            "아래 역할 중 한 개만 사용할 수 있어요" if single else "아래 역할을 여러 개 고를 수 있어요"
        )
        embed = discord.Embed(title=title or "역할 메뉴", description=desc, color=self.bot.embed_color)
        set_command_footer(embed, ctx.author)
        for role in roles:
            embed.add_field(name=role.name, value=role.mention, inline=True)

        options = [discord.SelectOption(label=r.name[:100], value=str(r.id)) for r in roles]
        options.append(discord.SelectOption(label="역할 해제", value=CLEAR_VALUE, emoji="❌",
                                            description="이 메뉴의 역할을 모두 뺍니다"))
        select = discord.ui.Select(
            custom_id=f"{PREFIX_ID}:{'s' if single else 'm'}",
            placeholder="역할 선택하기",
            min_values=1,
            max_values=1 if single else len(options),
            options=options,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(select)
        await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())

        await delete_command(ctx)

    # ---------- 선택 처리 (재시작 후에도 동작) ----------

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is not discord.InteractionType.component or not interaction.guild:
            return
        custom_id = (interaction.data or {}).get("custom_id", "")
        if not custom_id.startswith(PREFIX_ID + ":"):
            return

        single = custom_id.endswith(":s")
        selected = set((interaction.data or {}).get("values", []))
        member = interaction.user
        guild = interaction.guild

        # 메시지의 셀렉트 옵션에서 이 메뉴의 전체 역할 목록을 읽음
        menu_ids: list[int] = []
        for row in interaction.message.components:
            for comp in getattr(row, "children", []):
                if getattr(comp, "custom_id", None) == custom_id:
                    menu_ids = [int(o.value) for o in comp.options if o.value != CLEAR_VALUE]
        menu_roles = [r for r in (guild.get_role(i) for i in menu_ids) if r is not None]

        have = {r for r in menu_roles if r in member.roles}
        chosen = {r for r in menu_roles if str(r.id) in selected}
        if CLEAR_VALUE in selected:
            to_add, to_remove = set(), have                      # 전부 해제
        elif single:
            to_add, to_remove = chosen - have, have - chosen     # 고른 하나만 남김
        else:
            to_add, to_remove = chosen - have, chosen & have     # 다중: 고른 역할 토글
        bot_top = guild.me.top_role
        to_add = [r for r in to_add if r < bot_top]
        to_remove = [r for r in to_remove if r < bot_top]

        try:
            if to_remove:
                await member.remove_roles(*to_remove, reason="역할 메뉴")
            if to_add:
                await member.add_roles(*to_add, reason="역할 메뉴")
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ 봇 권한이 부족해서 역할을 바꿀 수 없어요. 관리자에게 봇 역할 위치를 확인해 달라고 해주세요.",
                ephemeral=True,
            )
            return

        parts = []
        if to_add:
            parts.append("추가: " + ", ".join(r.mention for r in to_add))
        if to_remove:
            parts.append("제거: " + ", ".join(r.mention for r in to_remove))
        await interaction.response.send_message(
            "✅ " + (" · ".join(parts) if parts else "바뀐 역할이 없어요."),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RoleMenu(bot))
