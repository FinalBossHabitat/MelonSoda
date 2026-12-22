"""Private server setup. Channel choices are staged until the manager saves."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from utils.monthly import month_key, month_start
from .welcome import DEFAULTS, PLACEHOLDER_HELP, render

log = logging.getLogger(__name__)
SECTIONS = {
    "home": "전체 설정", "welcome": "입장 인사", "leave": "퇴장 인사", "log": "메시지 로그",
    "tts": "채팅 TTS", "voice": "음악·음성 기본값", "recap": "월간 리캡",
}
CHANNELS = ("welcome", "leave", "log", "tts", "recap")
VOLUMES = {"music_volume": ("음악", 70), "speech_volume": ("TTS", 100), "effect_volume": ("효과음", 60)}


def authorized(interaction, owner, guild_id):
    return (interaction.guild_id == guild_id and interaction.user.id == owner
            and interaction.user.guild_permissions.manage_guild)


def validate_channel(guild, user, channel_id, kind):
    channel = guild.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel) or not channel.permissions_for(user).view_channel:
        return "확인할 수 있는 텍스트 채널을 선택해 주세요."
    perms = channel.permissions_for(guild.me)
    if not perms.view_channel or (kind != "tts" and not perms.send_messages):
        return "봇의 채널 보기와 메시지 전송 권한을 확인하세요."
    if kind in ("log", "recap") and not perms.embed_links:
        return "봇에 링크 첨부 권한이 필요해요."
    if kind == "log" and channel.permissions_for(guild.default_role).view_channel:
        return "메시지 로그는 @everyone에게 보이지 않는 비공개 채널을 선택하세요."


async def save_settings(bot, guild_id, changes):
    await bot.storage.update(guild_id, **changes)
    for field, cog_name, cache in (
        ("log_channel", "MessageLog", "_cache"),
        ("tts_channel", "TextToSpeech", "_channel_cache"),
        ("tts_muted_users", "TextToSpeech", "_muted_cache"),
    ):
        if field in changes and (cog := bot.get_cog(cog_name)):
            value = changes[field]
            getattr(cog, cache)[guild_id] = set(value) if field == "tts_muted_users" else value


def volume_changes(values):
    fields = list(VOLUMES) + ["idle_seconds"]
    changes = {key: int(values[key]) for key in fields}
    if any(not 0 <= changes[k] <= 100 for k in VOLUMES) or not 30 <= changes["idle_seconds"] <= 3600:
        raise ValueError
    return changes


class Editor(discord.ui.Modal):
    def __init__(self, panel):
        super().__init__(title=SECTIONS[panel.section], timeout=180)
        self.panel = panel
        self.inputs = {}
        if panel.section == "voice":
            for name, (label, default) in VOLUMES.items():
                self.add(name, label + " 음량 (0~100)", default)
            self.add("idle_seconds", "빈 채널에서 퇴장할 때까지 (30~3600초)", 120)
        else:
            name = panel.section + "_message"
            self.inputs[name] = discord.ui.TextInput(
                label="인사 문구 · 비우면 기본 문구로 복원", style=discord.TextStyle.paragraph,
                default=(panel.conf.get(name) or DEFAULTS[panel.section])[:1500], max_length=1500, required=False)
            self.add_item(self.inputs[name])

    def add(self, name, label, default):
        self.inputs[name] = discord.ui.TextInput(label=label, default=str(self.panel.conf.get(name, default)),
                                                max_length=4)
        self.add_item(self.inputs[name])

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        changes = {name: field.value.strip() or None for name, field in self.inputs.items()}
        if self.panel.section == "voice":
            try:
                changes = volume_changes(changes)
            except (ValueError, TypeError):
                await interaction.response.send_message("음량은 0~100, 퇴장 시간은 30~3600 사이의 정수로 입력하세요.", ephemeral=True)
                return
        await self.panel.refresh(interaction, changes)


class SettingsPanel(discord.ui.View):
    def __init__(self, bot, guild_id, owner, conf, section="home", pending=None):
        super().__init__(timeout=300)
        self.bot, self.guild_id, self.owner = bot, guild_id, owner
        self.conf, self.section, self.pending = conf, section, pending
        menu = discord.ui.Select(row=0, options=[
            discord.SelectOption(label=label, value=key, default=section == key) for key, label in SECTIONS.items()
        ])

        async def change_page(interaction):
            await self.refresh(interaction, section=menu.values[0])

        menu.callback = change_page
        self.add_item(menu)
        if section in CHANNELS:
            picker = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], row=1,
                                              placeholder="사용할 텍스트 채널 선택")

            async def choose(interaction):
                await self.refresh(interaction, pending=picker.values[0].id)

            picker.callback = choose
            self.add_item(picker)
            if pending:
                self.button("채널 저장", self.save, discord.ButtonStyle.success)
            self.button("끄기", self.disable, discord.ButtonStyle.danger)
            if section in DEFAULTS:
                self.button("문구 편집", self.edit)
            if section == "tts":
                users = discord.ui.UserSelect(placeholder="멤버 선택으로 TTS 뮤트 또는 해제", row=3)

                async def mute(interaction):
                    uid = users.values[0].id
                    muted = set(self.conf.get("tts_muted_users", []))
                    muted.symmetric_difference_update({uid})
                    await self.refresh(interaction, {"tts_muted_users": sorted(muted)})

                users.callback = mute
                self.add_item(users)
        if section == "voice":
            self.button("음량·퇴장 시간", self.edit)
            self.button("라디오 " + ("끄기" if conf.get("radio_default") else "켜기"), self.radio)
            self.button("자동 조절 " + ("끄기" if conf.get("ducking_default", True) else "켜기"), self.duck)
        self.button("새로고침", self.refresh)
        self.button("닫기", self.close)

    def button(self, label, callback, style=discord.ButtonStyle.secondary):
        button = discord.ui.Button(label=label, row=2, style=style)
        button.callback = callback
        self.add_item(button)

    async def interaction_check(self, interaction):
        if not self.is_finished() and authorized(interaction, self.owner, self.guild_id):
            return True
        await interaction.response.send_message("서버 관리 권한으로 /설정을 다시 열어 주세요.", ephemeral=True)
        return False

    def embed(self, member):
        section, conf = self.section, self.conf
        embed = discord.Embed(title=f"🍈 서버 설정  ·  {SECTIONS[section]}", color=self.bot.embed_color)
        for kind in CHANNELS:
            if section not in ("home", kind):
                continue
            channel_id = conf.get(kind + "_channel")
            embed.add_field(name=SECTIONS[kind], value=f"<#{channel_id}>" if channel_id else "꺼짐")
        if section in ("home", "voice"):
            summary = "  ·  ".join(f"{label} {conf.get(key, default)}%" for key, (label, default) in VOLUMES.items())
            summary += f"\n라디오 {'켬' if conf.get('radio_default') else '끔'}  ·  자동 조절 {'켬' if conf.get('ducking_default', True) else '끔'}"
            summary += f"  ·  빈 채널 퇴장 {conf.get('idle_seconds', 120)}초"
            embed.add_field(name="다음 음성 연결부터 적용", value=summary, inline=False)
        if section in DEFAULTS:
            embed.description = PLACEHOLDER_HELP
            text = render(conf.get(section + "_message") or DEFAULTS[section], member)
            embed.add_field(name="미리보기", value=text[:500] or "—", inline=False)
        elif section == "log":
            embed.description = "⚠️ 봇이 볼 수 있는 모든 채널의 작성·수정·삭제 내용을 기록합니다. 관리자 전용 채널을 사용하세요."
        elif section == "tts":
            muted = conf.get("tts_muted_users", [])
            embed.description = "봇과 같은 음성 채널에 있는 멤버의 일반 채팅을 읽어요."
            embed.add_field(name=f"뮤트 {len(muted)}명", value=" ".join(f"<@{uid}>" for uid in muted[:25]) or "없음", inline=False)
        elif section == "recap":
            embed.description = "다음 달 1일 오전 9시(한국 시간)부터 지난달 합계를 게시합니다. 개인 이름·곡명·어록은 제외해요."
        elif section == "home":
            embed.description = "아래 메뉴에서 항목을 선택하세요. 설정 변경은 서버 전체에 적용돼요."
        if self.pending:
            embed.add_field(name="저장 전", value=f"<#{self.pending}> · 채널 저장 버튼으로 적용하세요.", inline=False)
        embed.set_footer(text="서버 관리 전용  ·  5분 동안 입력이 없으면 만료돼요.")
        return embed

    async def refresh(self, interaction, changes=None, *, section=None, pending=None):
        await interaction.response.defer()
        try:
            if changes:
                latest = await self.bot.storage.get(self.guild_id)
                if any(latest.get(field) != self.conf.get(field) for field in changes):
                    await interaction.followup.send("다른 설정 변경이 있어 새로고침했어요. 다시 시도하세요.", ephemeral=True)
                else:
                    await save_settings(self.bot, self.guild_id, changes)
            conf = await self.bot.storage.get(self.guild_id)
        except Exception as exc:
            log.warning("설정 저장소 오류 guild=%s error=%s", self.guild_id, type(exc).__name__)
            await interaction.followup.send("설정을 확인할 수 없어요. 잠시 후 새로고침하세요.", ephemeral=True)
            return
        view = SettingsPanel(self.bot, self.guild_id, self.owner, conf, section or self.section, pending)
        await interaction.edit_original_response(embed=view.embed(interaction.user), view=view)
        self.stop()

    async def save(self, interaction):
        error = validate_channel(interaction.guild, interaction.user, self.pending, self.section)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
            return
        changes = {self.section + "_channel": self.pending}
        if self.section == "recap":
            changes["recap_since"] = month_key(month_start())
        await self.refresh(interaction, changes)

    async def disable(self, interaction):
        await self.refresh(interaction, {self.section + "_channel": None})

    async def edit(self, interaction):
        await interaction.response.send_modal(Editor(self))

    async def radio(self, interaction):
        await self.refresh(interaction, {"radio_default": not self.conf.get("radio_default", False)})

    async def duck(self, interaction):
        await self.refresh(interaction, {"ducking_default": not self.conf.get("ducking_default", True)})

    async def close(self, interaction):
        await interaction.response.edit_message(content="설정을 닫았어요.", embed=None, view=None)
        self.stop()


class Settings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="설정", aliases=["setup"], description="서버 채널과 음성 기본값을 한곳에서 관리해요")
    @discord.app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def settings(self, ctx):
        if not ctx.interaction:
            view = discord.ui.View(timeout=180)
            launch = discord.ui.Button(label="서버 설정 열기", style=discord.ButtonStyle.success)

            async def open_panel(interaction):
                if not authorized(interaction, ctx.author.id, ctx.guild.id):
                    await interaction.response.send_message("서버 관리 권한으로 /설정을 사용하세요.", ephemeral=True)
                    return
                await interaction.response.defer(thinking=True, ephemeral=True)
                conf = await self.bot.storage.get(ctx.guild.id)
                panel = SettingsPanel(self.bot, ctx.guild.id, ctx.author.id, conf)
                await interaction.edit_original_response(embed=panel.embed(interaction.user), view=panel)

            launch.callback = open_panel
            view.add_item(launch)
            await ctx.send(view=view)
            return
        await ctx.defer(ephemeral=True)
        conf = await self.bot.storage.get(ctx.guild.id)
        view = SettingsPanel(self.bot, ctx.guild.id, ctx.author.id, conf)
        await ctx.send(embed=view.embed(ctx.author), view=view, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Settings(bot))
