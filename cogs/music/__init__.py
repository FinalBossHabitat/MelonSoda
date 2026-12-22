from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Literal
from urllib.parse import unquote, urlsplit

import discord
from discord.ext import commands
from yt_dlp.utils import DownloadError

from audio.mixer import AudioMixer
from utils.command_embed import send_pages
from .dashboard import SAME_CHANNEL, run_dashboard
from .models import MAX_QUEUE, GuildPlayer, Track
from .playback import play_loop
from .radio import cancel_lookup, set_radio
from .soundcloud import media_entries, track_from_info, cache_stream
from .providers import SEARCH_RESULTS, default_site, is_youtube, match_query, route, search_query, youtube_failure
from .views import SearchView, blocked_video_view, queue_pages

log = logging.getLogger(__name__)
SITE_NAMES = {"youtube": "YouTube", "soundcloud": "SoundCloud"}
SITE_ALIASES = {"yt": "youtube", "유튜브": "youtube", "sc": "soundcloud",
                "사운드클라우드": "soundcloud", "기본값": "reset"}


class VoiceChannelRequired(commands.CheckFailure):
    pass


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self._search_sites: dict[str, str] = {}

    def _player(self, ctx: commands.Context) -> GuildPlayer:
        player = self.players.get(ctx.guild.id)
        if player is None:
            player = GuildPlayer(ctx.guild.id, ctx.channel, deque(), storage=self.bot.storage)
            self.players[ctx.guild.id] = player
        return player

    async def cog_check(self, ctx: commands.Context) -> bool:
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if getattr(ctx, "command", None) is self.search_site:
            return True
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.voice.is_connected() and not player.can_control(ctx.author):
            raise VoiceChannelRequired(SAME_CHANNEL)
        return True

    async def _ensure_voice(self, ctx: commands.Context, player: GuildPlayer) -> bool:
        async with player.connect_lock:
            if player.closing:
                await ctx.send("음성 연결을 종료하고 있어요. 잠시 후 다시 시도해 주세요.", ephemeral=True)
                return False
            return await self._connect(ctx, player)

    async def _connect(self, ctx: commands.Context, player: GuildPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return False
        target = ctx.author.voice.channel
        previous_voice = player.voice
        defaults = {}
        if not previous_voice:
            try:
                defaults = await self.bot.storage.get(ctx.guild.id)
            except Exception as exc:
                log.warning("음성 기본값 확인 실패 error=%s", type(exc).__name__)
        try:
            voice = ctx.voice_client
            if voice and voice.is_connected():
                if voice.channel != target:
                    await ctx.send(SAME_CHANNEL, ephemeral=True)
                    return False
            else:
                voice = await target.connect()
        except (discord.ClientException, asyncio.TimeoutError):
            log.exception("Discord 음성 연결 실패 guild=%s channel=%s", ctx.guild.id, target.id)
            await ctx.reply("음성 채널에 연결하지 못했어요. 봇의 음성 권한을 확인하고 다시 시도해 주세요.", mention_author=False)
            return False
        if not previous_voice:
            player.text_channel = ctx.channel
        player.voice = voice
        if (player.mixer is None or previous_voice is not voice
                or not (voice.is_playing() or voice.is_paused())):
            if player.mixer:
                player.mixer.cleanup()
            player.mixer = AudioMixer()
            if not previous_voice:
                player.apply_defaults(defaults)
            voice.play(player.mixer)
        log.info(
            "Discord 음성 연결 완료 guild=%s channel=%s",
            ctx.guild.id,
            target.id,
        )
        return True

    def _show_dashboard(self, player: GuildPlayer) -> None:
        if player.dashboard is None or player.dashboard.done():
            player.dashboard = asyncio.create_task(run_dashboard(player, self.bot.embed_color))
        player.changed.set()

    async def _enqueue(self, player: GuildPlayer, track: Track, member: discord.Member) -> None:
        if not player.can_control(member):
            raise commands.CommandError(SAME_CHANNEL)
        if player.quiz_task:
            raise commands.CommandError("음악 퀴즈가 끝난 뒤 재생해 주세요.")
        if len(player.queue) >= MAX_QUEUE:
            raise commands.CommandError(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.")
        cancel_lookup(player)
        track.requester_id = member.id
        player.queue.append(track)
        if player.task is None or player.task.done():
            player.task = asyncio.create_task(play_loop(player))
        self._show_dashboard(player)

    @commands.hybrid_command(name="입장", description="내 음성 채널에 봇을 초대해요", aliases=["참가", "join"])
    @commands.guild_only()
    async def join(self, ctx: commands.Context):
        await ctx.defer()
        player = self._player(ctx)
        if await self._ensure_voice(ctx, player):
            await ctx.reply(f"🔊 {player.voice.channel.mention}에 입장했어요.", mention_author=False)

    async def _search_site(self, key):
        if key not in self._search_sites:
            data = await self.bot.storage.record(key)
            site = data.get("site")
            self._search_sites.setdefault(key, site if site in SITE_NAMES else default_site())
        return self._search_sites[key]

    @commands.hybrid_command(name="검색사이트", aliases=["searchsite"], description="이 서버에서 내 음악 검색 사이트를 확인하거나 바꿔요")
    @commands.guild_only()
    @discord.app_commands.describe(site="사이트를 선택하세요. 생략하면 현재 설정을 확인해요.")
    @discord.app_commands.choices(site=[
        discord.app_commands.Choice(name="YouTube", value="youtube"),
        discord.app_commands.Choice(name="SoundCloud", value="soundcloud"),
        discord.app_commands.Choice(name="기본값", value="reset"),
    ])
    async def search_site(self, ctx: commands.Context, site: str = ""):
        await ctx.defer(ephemeral=True)
        key = f"music_search_{ctx.guild.id}_{ctx.author.id}"
        site = site.strip().lower()
        site = SITE_ALIASES.get(site, site)
        if site:
            if site not in SITE_NAMES and site != "reset":
                await ctx.send("YouTube, SoundCloud, 기본값 중에서 선택해 주세요.", ephemeral=True)
                return
            async with self.bot.storage.edit_record(key) as data:
                if site == "reset":
                    data.pop("site", None)
                else:
                    data["site"] = site
            self._search_sites[key] = default_site() if site == "reset" else site
        current = await self._search_site(key)
        await ctx.send(f"이 서버에서 내 기본 검색 사이트는 **{SITE_NAMES[current]}**예요. "
                       "`/재생`에 검색어를 입력하세요. 링크는 해당 사이트에서 재생해요.", ephemeral=True)

    @commands.hybrid_command(name="재생", description="검색어나 음악 링크, 첨부 파일로 재생해요", aliases=["play"])
    @discord.app_commands.describe(query="검색어(yt: 또는 sc:), 음악 링크, radio:HTTPS 주소", audio="첨부할 음악 파일")
    @commands.guild_only()
    async def play(self, ctx: commands.Context, audio: discord.Attachment | None = None, *, query: str = ""):
        await ctx.defer()
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return
        attachments = [audio] if ctx.interaction and audio else ctx.message.attachments
        audio_attachment = next((attachment for attachment in attachments
                                 if (attachment.content_type or "").startswith("audio/")
                                 or (attachment.filename.rsplit(".", 1)[-1].lower() in {"mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac", "wma"})), None)
        if audio and ctx.interaction and not audio_attachment:
            await ctx.send("음악 파일을 첨부해 주세요.", ephemeral=True)
            return
        if audio_attachment:
            player = self._player(ctx)
            if not await self._ensure_voice(ctx, player):
                return
            try:
                await self._enqueue(player, Track(
                    title=audio_attachment.filename,
                    webpage_url=audio_attachment.url,
                    duration=None,
                    requester=ctx.author.display_name,
                    direct_audio=True,
                ), ctx.author)
            except commands.CommandError as exc:
                await ctx.reply(str(exc), mention_author=False)
                return
            await ctx.reply(f"✅ **{audio_attachment.filename}**을(를) 재생 목록에 추가했어요.", mention_author=False)
            return
        if not query.strip():
            await ctx.reply("검색어, 음악 링크 또는 음악 파일을 첨부해 주세요.", mention_author=False)
            return
        try:
            kind, search = route(query)
        except ValueError as exc:
            await ctx.reply(str(exc), mention_author=False)
            return
        if kind == "match" or (kind == "search" and not query.strip().lower().startswith(("yt:", "sc:"))):
            try:
                site = await self._search_site(f"music_search_{ctx.guild.id}_{ctx.author.id}")
            except Exception as exc:
                log.warning("검색 설정 조회 실패 guild=%s error=%s", ctx.guild.id, type(exc).__name__)
                await ctx.reply("검색 설정을 읽지 못했어요. 검색어 앞에 yt: 또는 sc: 를 붙여 주세요.", mention_author=False)
                return
            if kind == "search":
                search = search_query(query.strip(), site)
        player = self._player(ctx)
        if not await self._ensure_voice(ctx, player):
            return
        try:
            if kind in ("radio", "file"):
                parts = urlsplit(search)
                label = parts.hostname if kind == "radio" else unquote(parts.path.split("/")[-1])
                results = [Track(discord.utils.escape_mentions(label[:160]), search, None,
                                 ctx.author.display_name, direct_audio=True, external=True, live=kind == "radio")]
            else:
                if kind == "match":
                    key = ("match", search, site)
                    search = player.media.get(key)
                    if not search:
                        search = await asyncio.to_thread(match_query, key[1], site)
                        player.media.put(key, search, 120)
                entries = player.media.get(search)
                if entries is None:
                    entries = await asyncio.wait_for(asyncio.to_thread(media_entries, search), 30)
                    if entries:
                        # Retain only small display fields, never the full format list.
                        fields = ("title", "webpage_url", "original_url", "url", "duration", "thumbnail", "is_live")
                        if kind == "site" and len(entries) == 1:
                            cache_stream(player.media, entries[0].get("webpage_url"), entries[0])
                        entries = [{k: item.get(k) for k in fields} for item in entries]
                        player.media.put(search, entries, 120)
                results = [track for info in entries if (track := track_from_info(info, ctx.author.display_name))]
        except (DownloadError, TimeoutError, OSError, ValueError) as exc:
            reason = youtube_failure(exc) if is_youtube(search) else None
            log.warning("음악 검색 실패 guild=%s kind=%s error=%s reason=%s",
                        ctx.guild.id, kind, type(exc).__name__, reason)
            view = blocked_video_view(player, ctx.author.id, search, exc)
            await ctx.reply(reason or "음악을 찾지 못했어요. 공개 곡 링크나 다른 검색어를 사용해 주세요.",
                            mention_author=False, view=view)
            return
        except Exception as exc:
            log.warning("음악 처리 실패 guild=%s error=%s", ctx.guild.id, type(exc).__name__)
            await ctx.reply("음악을 불러오지 못했어요. 잠시 후 다시 시도해 주세요.", mention_author=False)
            return
        if not player.can_control(ctx.author):
            await ctx.send(SAME_CHANNEL, ephemeral=True)
            return
        if not results:
            message = "YouTube에서 재생 가능한 영상을 찾지 못했어요." if is_youtube(search) else "검색 결과가 없어요."
            await ctx.reply(message + " 다른 검색어나 음악 링크로 시도해 주세요.", mention_author=False)
            return
        if kind in ("site", "file", "radio"):
            if player.quiz_task:
                await ctx.send("음악 퀴즈가 끝난 뒤 재생해 주세요.", ephemeral=True)
                return
            available_slots = MAX_QUEUE - len(player.queue)
            if available_slots <= 0:
                await ctx.reply(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.", mention_author=False)
                return
            added = results[:available_slots]
            for track in added:
                await self._enqueue(player, track, ctx.author)
            if len(added) == 1:
                message = f"✅ **{discord.utils.escape_mentions(added[0].title[:160])}** 을(를) 재생 목록에 추가했어요."
            else:
                message = f"✅ {added[0].platform} 목록에서 {len(added)}곡을 재생 목록에 추가했어요."
            await ctx.reply(message, mention_author=False)
            return
        prompt = "비슷한 곡을 찾았어요. 재생할 버전을 골라 주세요." if kind == "match" else "검색 결과에서 곡을 골라 주세요."
        await ctx.reply(prompt, view=SearchView(self, player, ctx.author, results[:SEARCH_RESULTS]), mention_author=False)

    @commands.hybrid_command(name="라디오", description="대기 목록이 끝나면 SoundCloud 추천 곡을 재생해요", aliases=["radio"])
    @commands.guild_only()
    async def radio(self, ctx, mode: Literal["켜기", "끄기", "상태"] = "상태"):
        player = self.players.get(ctx.guild.id)
        if not player or not player.can_control(ctx.author):
            await ctx.send("먼저 /입장 또는 /재생으로 음성 채널에 연결해 주세요.", ephemeral=True)
            return
        if mode == "상태":
            reply = f"📻 라디오 {'켬' if player.radio else '끔'}  {player.radio_status}"
        else:
            reply = set_radio(player, mode == "켜기")
            self._show_dashboard(player)
        await ctx.send(reply, ephemeral=True)

    @commands.hybrid_command(name="일시정지", description="음악 재생을 잠시 멈춰요", aliases=["pause"])
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        await ctx.reply(player.pause(True) if player else "재생 중인 곡이 없어요.", mention_author=False)

    @commands.hybrid_command(name="계속", description="멈춘 음악을 이어서 재생해요", aliases=["resume", "재개"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        await ctx.reply(player.pause(False) if player else "재생 중인 곡이 없어요.", mention_author=False)

    @commands.hybrid_command(name="배속", description="음악 재생 속도를 조절해요", aliases=["speed"])
    @discord.app_commands.describe(rate="재생 속도 (0.5~2)")
    @commands.guild_only()
    async def speed(self, ctx: commands.Context, rate: float):
        if not 0.5 <= rate <= 2.0:
            await ctx.reply("배속은 0.5부터 2.0까지 설정할 수 있어요.", mention_author=False)
            return
        player = self.players.get(ctx.guild.id)
        await ctx.reply(player.restart(speed=rate) if player else "재생 중인 곡이 없어요.", mention_author=False)

    @commands.hybrid_command(name="음량", description="현재 음성 채널의 음악, 효과음 또는 TTS 음량을 조절해요", aliases=["volume"])
    @discord.app_commands.describe(level="음량 (0~100)", target="음악, 효과음 또는 TTS")
    @commands.guild_only()
    async def volume(self, ctx: commands.Context, level: int, target: Literal["음악", "TTS", "효과음"] = "음악"):
        player = self.players.get(ctx.guild.id)
        if not player or not player.mixer or not player.can_control(ctx.author):
            await ctx.send(SAME_CHANNEL, ephemeral=True)
            return
        if not 0 <= level <= 100:
            await ctx.send("음량은 0부터 100까지 설정할 수 있어요.", ephemeral=True)
            return
        if target == "음악":
            player.mixer.music_volume = level
        elif target == "효과음":
            player.mixer.effect_volume = level
        else:
            player.mixer.speech_volume = level
        player.changed.set()
        await ctx.reply(f"🔊 {target} 음량을 {level}%로 설정했어요.", mention_author=False)

    @commands.hybrid_command(name="플레이어", description="현재 음성 채널의 음악 조작 패널을 열어요", aliases=["player"])
    @commands.guild_only()
    async def dashboard(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if not player or not player.can_control(ctx.author):
            await ctx.send("먼저 /입장 명령으로 봇을 초대해 주세요.", ephemeral=True)
            return
        if player.panel:
            try:
                await player.panel.channel.fetch_message(player.panel.id)
            except discord.NotFound:
                player.panel = None
            except discord.HTTPException:
                pass
        if player.panel:
            await ctx.send(f"🍈 [플레이어 열기]({player.panel.jump_url})", ephemeral=True)
        else:
            player.text_channel = ctx.channel
            self._show_dashboard(player)
            await ctx.send("🍈 이 채널에 플레이어를 표시할게요.", ephemeral=True)

    @commands.hybrid_command(name="스킵", description="다음 곡으로 넘어가요", aliases=["skip"])
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        await ctx.reply(player.skip() if player else "스킵할 곡이 없어요.", mention_author=False)

    @commands.hybrid_command(name="반복", description="곡 또는 목록 반복을 설정해요", aliases=["repeat"])
    @discord.app_commands.describe(mode="반복 방식 (기본값은 목록)")
    @discord.app_commands.choices(mode=[discord.app_commands.Choice(name=v, value=v) for v in ['끄기', '곡', '목록']])
    @commands.guild_only()
    async def repeat(self, ctx: commands.Context, mode: str = "목록"):
        modes = {"끄기": "off", "곡": "track", "목록": "queue", "off": "off", "track": "track", "queue": "queue"}
        player = self.players.get(ctx.guild.id)
        if not player:
            await ctx.reply("음악 재생 목록이 없어요.", mention_author=False)
            return
        if mode.lower() not in modes:
            await ctx.reply("사용법: `ㅁ반복 끄기|곡|목록`", mention_author=False)
            return
        player.repeat = modes[mode.lower()]
        player.changed.set()
        label = {"off": "끔", "track": "곡 반복", "queue": "목록 반복"}[player.repeat]
        await ctx.reply(f"🔁 반복 모드: **{label}**", mention_author=False)

    @commands.hybrid_command(name="목록", description="현재 곡과 대기 중인 곡을 확인해요", aliases=["queue", "재생목록"])
    @commands.guild_only()
    async def queue(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if not player or (not player.current and not player.queue):
            await ctx.reply("재생 목록이 비어 있어요.", mention_author=False)
            return
        await send_pages(ctx, queue_pages(player, self.bot.embed_color))

    @commands.hybrid_command(name="퇴장", description="음악을 멈추고 음성 채널에서 나가요", aliases=["stop"])
    @commands.guild_only()
    async def leave(self, ctx: commands.Context):
        await ctx.defer()
        player = self.players.get(ctx.guild.id)
        if not player or not player.can_control(ctx.author):
            await ctx.reply("봇과 같은 음성 채널에 있지 않아요.", mention_author=False)
            return
        await self._close_session(player)
        await ctx.reply("👋 음성 채널에서 나왔어요.", mention_author=False)

    async def _close_session(self, player: GuildPlayer, *, disconnect: bool = True):
        async with player.connect_lock:
            if player.closing:
                return
            player.closing = True
            player.queue.clear()
            tasks = [t for t in (player.task, player.dashboard, player.idle_task, player.quiz_task, player.radio_task)
                     if t and t is not asyncio.current_task() and not t.done()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if player.mixer:
                player.mixer.cleanup()
            try:
                if disconnect and player.voice:
                    await player.voice.disconnect(force=True)
            finally:
                if self.players.get(player.guild_id) is player:
                    self.players.pop(player.guild_id)
            if player.writes:
                await asyncio.gather(*player.writes, return_exceptions=True)
            if player.panel:
                try:
                    await player.panel.edit(content="🍈 음성 연결을 종료했어요.", embed=None, view=None)
                except discord.HTTPException:
                    pass

    async def _leave_if_empty(self, player: GuildPlayer):
        await asyncio.sleep(player.idle_seconds)
        if (player.voice and player.voice.is_connected()
                and not any(not m.bot for m in player.voice.channel.members)):
            await self._close_session(player)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        player = self.players.get(member.guild.id)
        if not player or player.closing or not player.voice or before.channel == after.channel:
            return
        channel = player.voice.channel
        if member == self.bot.user and not after.channel and channel in (before.channel, None):
            await self._close_session(player, disconnect=False)
            return
        if not channel or channel not in (before.channel, after.channel):
            return
        if any(not m.bot for m in channel.members):
            if player.idle_task:
                player.idle_task.cancel()
                player.idle_task = None
        elif not player.idle_task or player.idle_task.done():
            player.idle_task = asyncio.create_task(self._leave_if_empty(player))

    async def cog_unload(self) -> None:
        for player in list(self.players.values()):
            await self._close_session(player)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
