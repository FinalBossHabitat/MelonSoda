"""Server soundboard and personal SoundCloud collections."""

from __future__ import annotations

import asyncio
import base64
import io
import re
import subprocess
from typing import Literal
from urllib.parse import urlsplit

import discord
from discord.ext import commands

from audio.pcm import FRAME_BYTES
from .music.dashboard import SAME_CHANNEL
from .music.radio import cancel_lookup
from .music.models import MAX_QUEUE, Track
from .music.views import _queue_text
from .quiz import play_quiz


def playlist_key(guild_id, user_id):
    return f"lists_{guild_id}_{user_id}"


def snapshot(tracks):
    saved = []
    for track in tracks:
        if track.direct_audio:
            continue
        url = urlsplit(track.webpage_url)
        if url.scheme not in ("http", "https") or not (
            url.hostname == "soundcloud.com" or (url.hostname or "").endswith(".soundcloud.com")
        ):
            continue
        saved.append({"title": track.title[:200], "url": track.webpage_url, "duration": track.duration})
    return saved


def encode_clip(raw: bytes) -> str:
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
        "-format_whitelist", "mp3,wav,ogg,flac,aac,mov,mp4,m4a,3gp,3g2,mj2",
        "-threads", "1", "-i", "pipe:0", "-vn", "-map_metadata", "-1",
        "-t", "5", "-ac", "1", "-ar", "24000", "-b:a", "64k", "-f", "mp3", "pipe:1",
    ], input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=True)
    if not 200 <= len(result.stdout) <= 48000:
        raise ValueError("Invalid clip")
    return base64.b64encode(result.stdout).decode("ascii")


class ClipSource(discord.AudioSource):
    """Decode a maximum of five seconds (960 KB) before mixing."""

    def __init__(self, clip):
        result = subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "mp3", "-i", "pipe:0",
            "-t", "5", "-ac", "2", "-ar", "48000", "-f", "s16le", "pipe:1",
        ], input=base64.b64decode(clip), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
           timeout=6, check=True)
        self.frames = io.BytesIO(result.stdout)

    def read(self):
        frame = self.frames.read(FRAME_BYTES)
        return frame.ljust(FRAME_BYTES, b"\x00") if frame else b""

    def cleanup(self):
        if hasattr(self, "frames"):
            self.frames.close()


def valid_name(name):
    return bool(re.fullmatch(r"[\w 가-힣-]{1,24}", name))


class Library(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.encoding = asyncio.Semaphore(2)
        self.quizzes = {}
        self.effects = {}

    async def cog_unload(self):
        tasks = list(self.quizzes.values()) + list(self.effects.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @commands.hybrid_command(name="플리", aliases=["playlist"], description="내 재생 목록을 저장하고 다시 불러와요")
    @commands.guild_only()
    async def playlist(self, ctx, action: Literal["목록", "저장", "보기", "재생", "삭제", "추가", "제거"] = "목록",
                       name: str = "즐겨찾기", number: int | None = None):
        name = name.strip()
        if not valid_name(name):
            await ctx.send("이름은 글자·숫자·공백·밑줄·하이픈으로 1~24자까지 가능해요.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        key = playlist_key(ctx.guild.id, ctx.author.id)
        music = self.bot.get_cog("Music")
        player = music.players.get(ctx.guild.id)
        if action in ("저장", "추가"):
            if not player or not player.can_control(ctx.author):
                await ctx.send(SAME_CHANNEL, ephemeral=True)
                return
            tracks = [player.current] if player.current else []
            if action == "저장":
                tracks.extend(player.queue)
            items = snapshot(tracks)
            if not items:
                await ctx.send("저장할 SoundCloud 곡이 없어요. 첨부 파일은 저장할 수 없어요.", ephemeral=True)
                return
        if action in ("저장", "추가", "삭제", "제거"):
            async with self.bot.storage.edit_record(key) as lists:
                if action == "삭제":
                    reply = f"🗑️ {name} 목록을 삭제했어요." if lists.pop(name, None) else "목록이 없어요."
                elif action == "제거":
                    if number and 1 <= number <= len(lists.get(name, [])):
                        lists[name].pop(number - 1)
                        if not lists[name]:
                            del lists[name]
                        reply = f"{name}에서 {number}번 곡을 뺐어요."
                    else:
                        reply = "보기에서 확인한 곡 번호를 입력해 주세요."
                elif name not in lists and len(lists) >= 10:
                    reply = "목록은 10개까지 저장할 수 있어요."
                elif action == "저장" and name in lists:
                    reply = "이미 있는 이름이에요. 다른 이름을 사용하거나 기존 목록을 삭제해 주세요."
                elif len(lists.get(name, [])) + len(items) > MAX_QUEUE:
                    reply = f"한 목록에 {MAX_QUEUE}곡까지 저장할 수 있어요."
                else:
                    lists.setdefault(name, []).extend(items)
                    reply = f"💚 {name}에 {len(items)}곡을 저장했어요."
                    if len(items) < len(tracks):
                        reply += " 첨부 파일 등 다시 재생할 수 없는 곡은 제외했어요."
            await ctx.send(reply, ephemeral=True)
            return

        lists = await self.bot.storage.record(key)
        saved = lists.get(name)
        if action == "목록":
            text = "\n".join(f"**{n}** · {len(v)}곡" for n, v in lists.items())
            await ctx.send(text or "재생 중에 `/플리 추가`로 즐겨찾기를 만들어 보세요.", ephemeral=True)
        elif not saved:
            await ctx.send("저장된 목록이 없어요.", ephemeral=True)
        elif action == "보기":
            text = "\n".join(f"{i}. {_queue_text(t['title'], 35)}" for i, t in enumerate(saved, 1))
            await ctx.send(embed=discord.Embed(title=name, description=text, color=self.bot.embed_color), ephemeral=True)
        else:
            player = music._player(ctx)
            if not await music._ensure_voice(ctx, player):
                return
            if not player.can_control(ctx.author):
                await ctx.send(SAME_CHANNEL, ephemeral=True)
                return
            if player.quiz_task:
                await ctx.send("음악 퀴즈가 끝난 뒤 재생해 주세요.", ephemeral=True)
                return
            if len(player.queue) + len(saved) > MAX_QUEUE:
                await ctx.send("대기 목록에 공간이 부족해요. 곡을 비운 뒤 다시 시도해 주세요.", ephemeral=True)
                return
            for item in saved:
                track = Track(item["title"], item["url"], item["duration"], ctx.author.display_name)
                await music._enqueue(player, track, ctx.author)
            await ctx.send(f"🎧 {name} · {len(saved)}곡을 대기 목록에 넣었어요.", ephemeral=True)

    @commands.hybrid_command(name="효과음", aliases=["soundboard"], description="서버의 짧은 효과음을 관리하고 재생해요")
    @commands.guild_only()
    @commands.cooldown(1, 3, commands.BucketType.member)
    async def soundboard(self, ctx, action: Literal["목록", "등록", "재생", "삭제"] = "목록",
                         name: str = "", audio: discord.Attachment | None = None):
        key = f"sounds_{ctx.guild.id}"
        name = name.strip()
        if action != "목록" and not valid_name(name):
            await ctx.send("효과음 이름은 글자·숫자·공백·밑줄·하이픈으로 1~24자까지 가능해요.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        if action == "등록":
            if not audio or not 0 < audio.size <= 2 * 1024 ** 2:
                await ctx.send("2 MiB 이하의 오디오를 첨부해 주세요. 처음 5초를 저장해요.", ephemeral=True)
                return
            try:
                async with self.encoding:
                    clip = await asyncio.to_thread(encode_clip, await audio.read())
            except (subprocess.SubprocessError, ValueError, discord.HTTPException):
                await ctx.send("오디오를 읽을 수 없어요. MP3 또는 WAV로 다시 시도해 주세요.", ephemeral=True)
                return
        if action in ("등록", "삭제"):
            async with self.bot.storage.edit_record(key) as board:
                if action == "등록":
                    if name in board:
                        reply = "이미 사용 중인 이름이에요."
                    elif len(board) >= 20:
                        reply = "서버당 효과음은 20개까지 등록할 수 있어요."
                    else:
                        board[name] = {"owner": ctx.author.id, "clip": clip}
                        reply = f"🔔 서버 효과음 {name}을 등록했어요."
                elif name not in board:
                    reply = "해당 효과음이 없어요."
                elif board[name]["owner"] == ctx.author.id or ctx.author.guild_permissions.manage_guild:
                    del board[name]
                    reply = f"{name}을 삭제했어요."
                else:
                    reply = "등록자와 서버 관리자만 삭제할 수 있어요."
            await ctx.send(reply, ephemeral=True)
            return
        board = await self.bot.storage.record(key)
        if action == "목록":
            await ctx.send("🔔 " + (" · ".join(sorted(board)) or "등록된 효과음이 없어요."), ephemeral=True)
            return
        if name not in board:
            await ctx.send("해당 효과음이 없어요.", ephemeral=True)
            return
        music = self.bot.get_cog("Music")
        player = music._player(ctx)
        if not await music._ensure_voice(ctx, player):
            return
        if not player.can_control(ctx.author):
            await ctx.send(SAME_CHANNEL, ephemeral=True)
            return
        if ctx.guild.id in self.effects or ctx.guild.id in self.quizzes:
            await ctx.send("효과음이나 음악 퀴즈가 끝나면 다시 시도해 주세요.", ephemeral=True)
            return
        self.effects[ctx.guild.id] = asyncio.current_task()
        try:
            async with self.encoding:
                source = await asyncio.to_thread(ClipSource, board[name]["clip"])
            if not player.can_control(ctx.author):
                source.cleanup()
                await ctx.send(SAME_CHANNEL, ephemeral=True)
                return
            mixer = player.mixer
            layer = mixer.add(source, asyncio.get_running_loop(), effect=True)
            try:
                await ctx.send(f"🔔 {name}", ephemeral=True)
                await asyncio.wait_for(layer.finished.wait(), timeout=10)
            finally:
                mixer.remove(layer)
        except (asyncio.TimeoutError, subprocess.SubprocessError, ValueError):
            await ctx.send("효과음을 재생할 수 없어요.", ephemeral=True)
        finally:
            self.effects.pop(ctx.guild.id, None)

    @commands.hybrid_command(name="음악퀴즈", description="내 플리에서 무작위로 한 곡을 듣고 제목을 맞혀요")
    @commands.guild_only()
    async def quiz(self, ctx, name: str = "즐겨찾기"):
        await ctx.defer()
        guild_id = ctx.guild.id
        saved = await self.bot.storage.record(playlist_key(guild_id, ctx.author.id))
        choices = {item["title"][:38]: item for item in saved.get(name.strip(), [])}
        if len(choices) < 3:
            await ctx.send("제목이 다른 곡 3개 이상이 담긴 내 플리를 지정해 주세요.")
            return
        music = self.bot.get_cog("Music")
        player = music._player(ctx)
        if not await music._ensure_voice(ctx, player):
            return
        if player.current or player.queue or guild_id in self.quizzes or guild_id in self.effects:
            await ctx.send("음악과 효과음 재생이 끝난 뒤 퀴즈를 시작해 주세요.")
            return
        cancel_lookup(player)
        self.quizzes[guild_id] = player.quiz_task = asyncio.current_task()
        try:
            await play_quiz(ctx, player, list(choices.values()))
        finally:
            player.quiz_task = None
            self.quizzes.pop(guild_id, None)


async def setup(bot):
    await bot.add_cog(Library(bot))
