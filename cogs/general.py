"""도움말 / 핑."""

from __future__ import annotations

import discord
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footers


class HelpView(discord.ui.View):
    def __init__(self, pages: list[discord.Embed], owner_id: int) -> None:
        super().__init__(timeout=180)
        self.pages = pages
        self.owner_id = owner_id
        self.page = 0
        self.help_message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1
        self.page_count.label = f"{self.page + 1}/{len(self.pages)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("이 도움말을 요청한 사람만 페이지를 넘길 수 있어요.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.help_message:
            try:
                await self.help_message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="<", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page -= 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)

    @discord.ui.button(label="1/4", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_count(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page += 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)


class General(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="도움", aliases=["help"])
    async def help(self, ctx: commands.Context):
        p = self.bot.command_prefix
        pages = [
            self._help_page(p, "🍞 기본 명령어", [
                ("🔎 기본", f"`{p}핑` — 응답 시간 확인\n`{p}도움` — 이 도움말 보기"),
                ("🎞️ 움짤", f"`{p}움짤 [캡션]`\n이미지·URL·커스텀 이모지를 첨부하거나 이미지에 답장하세요."),
                ("🪞 이미지 거울", f"`{p}거울 <위|아래|왼쪽|오른쪽>`\n이미지를 선택한 방향으로 반사해 붙여요. 이미지·URL을 첨부하거나 이미지에 답장하세요."),
                ("👤 유저 정보·어록", f"`{p}유저 @멤버`\n프로필과 📌 반응을 2개 이상 받은 메시지를 보여줘요."),
                ("⌨️ 한/영 변환", f"`{p}안드로어 dkssud` → 안녕 · `{p}역안드로어 안녕` → dkssud\n짧은 명령: `{p}안`, `{p}역안` · 답장으로도 변환할 수 있어요."),
            ]),
            self._help_page(p, "🎮 게임 명령어", [
                ("끝말잇기", f"`{p}끝말잇기` — 버튼으로 참가자를 모아 끝말잇기를 시작해요."),
                ("타자 연습", f"`{p}타자` — 문장 타자 연습\n`{p}타자취소` — 진행 중인 연습 취소"),
                ("🎵 음악", f"`{p}입장` — 음성 채널 입장\n`{p}재생 <검색어 또는 SoundCloud 링크>` — 검색 결과에서 선택하거나 링크 재생 (음악 파일 첨부도 가능)\n`{p}일시정지` · `{p}계속` · `{p}배속 <0.5~2>` · `{p}스킵`\n`{p}반복 [끄기|곡|목록]` · `{p}목록` · `{p}퇴장`"),
                ("🗣️ 채팅 TTS", f"`/tts on` · `/tts off` · `/tts skip` — TTS 켜기·끄기·건너뛰기\n`/tts speed` · `/tts settings` — 말하기 속도 설정·확인\n관리 권한: `/tts mute` · `/tts unmute`\n접두사 명령: `{p}tts 켜기` · `{p}tts 끄기` · `{p}tts스킵` · `{p}tts속도` · `{p}tts설정` · `{p}tts뮤트` · `{p}tts뮤트해제`\n기본 목소리로 읽고 이모지는 이름으로 읽어요."),
            ]),
            self._help_page(p, "🛡️ 서버 관리 명령어", [
                ("👋 입장·퇴장 · 서버 관리 권한", f"설정: `{p}입장설정 #채널 [메시지]` · `{p}퇴장설정 #채널 [메시지]`\n끄기: `{p}입장끄기` · `{p}퇴장끄기`\n테스트·확인: `{p}입장테스트` · `{p}퇴장테스트` · `{p}설정확인`\n변수: `{{user}}` `{{name}}` `{{username}}` `{{server}}` `{{count}}`"),
                ("📝 메시지 로그 · 서버 관리 권한", f"`{p}로그설정 #채널` · `{p}로그끄기`\n메시지 작성·수정·삭제를 기록해요."),
                ("🎭 역할 메뉴 · 역할 관리 권한", f"`{p}역할메뉴 [단일|다중] @역할... [제목]`\n드롭다운으로 역할을 고르는 메시지를 만들어요."),
            ]),
            self._help_page(p, "⏱️ 타임아웃", [
                ("멤버 타임아웃 권한 필요", f"설정: `{p}타임아웃 @유저 <시간> [사유]` (별칭 `{p}탐아`)\n해제: `{p}타임아웃해제 @유저` (별칭 `{p}탐아해제`)"),
                ("시간 입력 예시", "`30초`, `10분`, `2시간`, `1시간30분` (최대 28일)"),
                ("시각 입력 예시", "`15:30까지`, `오후 3시까지` (한국시간, 종료 후 자동 해제)"),
            ]),
        ]
        view = HelpView(pages, ctx.author.id)
        set_command_footers(pages, ctx.author)
        message = await ctx.send(embed=pages[0], view=view)
        view.help_message = message
        await delete_command(ctx)

    def _help_page(self, prefix: str, title: str, fields: list[tuple[str, str]]) -> discord.Embed:
        embed = discord.Embed(
            title=f"🍞 FrenchToast · {title}",
            description=f"명령어 앞에 `{prefix}`를 붙여 사용하세요.",
            color=self.bot.embed_color,
        )
        for name, value in fields:
            embed.add_field(name=name, value=value, inline=False)
        if self.bot.user:
            embed.set_thumbnail(url=self.bot.user.display_avatar.url)
        return embed

    @commands.command(name="핑", aliases=["ping"])
    async def ping(self, ctx: commands.Context):
        await ctx.reply(f"🏓 퐁! `{self.bot.latency * 1000:.0f}ms`", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
