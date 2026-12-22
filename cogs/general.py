"""도움말 / 핑."""

from __future__ import annotations

import discord
from discord.ext import commands
from utils.command_embed import send_pages


class General(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(name="도움", description="명령어와 사용 예시를 카테고리별로 확인해요", aliases=["help"])
    async def help(self, ctx: commands.Context):
        p = self.bot.command_prefix
        pages = [
            self._help_page(p, "기본 명령어", [
                ("🔎 기본", f"`{p}핑` — 응답 시간 확인\n`{p}도움` — 이 도움말 보기"),
                ("🍈 월간 리캡", f"`{p}리캡` — 개인과 서버의 음악·게임 기록을 이번 달과 지난달로 나눠 봐요. 상세 내용은 본인만 볼 수 있어요."),
                ("🎞️ 움짤", f"`{p}움짤 [캡션]`\n이미지·URL·커스텀 이모지를 첨부하거나 이미지에 답장하세요."),
                ("🪞 이미지 거울", f"`{p}거울 <위|아래|왼쪽|오른쪽>`\n이미지를 선택한 방향으로 반사해 붙여요. 이미지·URL을 첨부하거나 이미지에 답장하세요."),
                ("👤 유저 정보·어록", f"`{p}유저 [@멤버]`\n프로필 아래 버튼으로 읽기 권한이 있는 📌 어록을 나만 볼 수 있어요."),
                ("⌨️ 한/영 변환", f"`{p}안드로어 dkssud` → 안녕 · `{p}역안드로어 안녕` → dkssud\n짧은 명령: `{p}안`, `{p}역안` · 답장으로도 변환할 수 있어요."),
            ]),
            self._help_page(p, "🎮 게임 명령어", [
                ("끝말잇기", f"`{p}끝말잇기` — 버튼으로 참가자를 모아 끝말잇기를 시작해요."),
                ("🏁 멀티플레이", f"`{p}타자대결` — 45초 안에 먼저 정확히 입력하세요.\n`{p}끝말대회` — 최대 3분씩 세 판을 겨뤄요.\n`{p}음악퀴즈 [플리 이름]` — 3곡 이상 저장한 뒤 음성 채널에서 음악을 맞혀 보세요."),
                ("🏅 게임 카드", f"`{p}프로필 [@멤버]` — 서버별 승수, 최고 타수와 업적 7개를 확인해요."),
                ("타자 연습", f"`{p}타자` — 문장 타자 연습\n`{p}타자취소` — 진행 중인 연습 취소"),
            ]),
            self._help_page(p, "🎧 음악·TTS", [
                ("🎵 음악", f"`{p}입장` — 음성 채널 입장\n`{p}검색사이트 [유튜브|사운드클라우드|기본값]` — 내 검색 사이트 확인·변경\n`{p}재생 <검색어 또는 음악 링크>` — yt: 유튜브 · sc: 사운드클라우드 · 링크/첨부 파일 재생\n`{p}일시정지` · `{p}계속` · `{p}배속 <0.5~2>` · `{p}스킵`\n`{p}반복 [끄기|곡|목록]` · `{p}목록` · `{p}퇴장`"),
                ("🎛️ 플레이어", f"`{p}플레이어` — 같은 음성 채널에서 10초 이동·섞기·자동 음량 조절\n`{p}음량 70 음악` · `{p}음량 100 TTS` — 각각 0~100으로 설정해요. 음악을 멈춰도 TTS는 계속돼요."),
                ("📻 서버 라디오", f"`{p}라디오 켜기|끄기|상태` — 재생 목록이 끝나면 SoundCloud 추천 곡을 이어 들어요. 플레이어에서도 켜고 끌 수 있어요."),
                ("💚 내 플리", f"`{p}플리 저장 드라이브` — 현재 곡과 대기 곡을 저장해요.\n`{p}플리 추가` — 지금 곡을 즐겨찾기에 추가해요.\n`{p}플리 목록|보기|재생|제거|삭제 [이름] [곡 번호]`"),
                ("🔔 효과음", f"`{p}효과음 등록 박수` + 오디오 파일 (2 MiB, 처음 5초)\n`{p}효과음 목록|재생|삭제 [이름]` · `{p}음량 60 효과음`"),
                ("🗣️ 채팅 TTS", f"`/tts on` · `/tts off` · `/tts skip` — TTS 켜기·끄기·건너뛰기\n`/tts speed` · `/tts settings` — 말하기 속도 설정·확인\n관리 권한: `/tts mute` · `/tts unmute`\n접두사 명령: `{p}tts 켜기` · `{p}tts 끄기` · `{p}tts스킵` · `{p}tts속도` · `{p}tts설정` · `{p}tts뮤트` · `{p}tts뮤트해제`\n`/tts voice` — 선희·인준과 높이 선택 · `/tts dictionary` — 개인 발음 사전"),
            ]),
            self._help_page(p, "🛡️ 서버 관리 명령어", [
                ("🍈 서버 설정", f"`{p}설정` — 인사 문구와 채널, 메시지 로그, 채팅 TTS, 음성 기본값, 월간 리캡을 관리해요. 서버 관리 권한이 필요해요."),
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
        await send_pages(ctx, pages, private=True)

    def _help_page(self, prefix: str, title: str, fields: list[tuple[str, str]]) -> discord.Embed:
        embed = discord.Embed(
            title=f"🍈 MelonSoda · {title}",
            description=f"슬래시 명령어(예: `/유저`) 또는 아래의 `{prefix}` 명령어를 사용하세요. 답장과 별칭은 `{prefix}`로 사용하세요.",
            color=self.bot.embed_color,
        )
        for name, value in fields:
            embed.add_field(name=name, value=value, inline=False)
        if self.bot.user:
            embed.set_thumbnail(url=self.bot.user.display_avatar.url)
        return embed

    @commands.hybrid_command(name="핑", description="봇의 응답 시간을 확인해요", aliases=["ping"])
    async def ping(self, ctx: commands.Context):
        await ctx.reply(f"🏓 퐁! `{self.bot.latency * 1000:.0f}ms`", mention_author=False, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
