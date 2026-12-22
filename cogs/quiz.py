"""One short multiple-choice round on an idle voice connection."""

import asyncio
import logging
import random

import discord

from utils.achievements import award, badge_notice
from .music.dashboard import SAME_CHANNEL
from .music.playback import stream_source
from .music.soundcloud import extract_stream
from .music.views import _queue_text

log = logging.getLogger(__name__)


class QuizView(discord.ui.View):
    def __init__(self, player, choices, answer):
        super().__init__(timeout=15)
        self.player = player
        self.answer = answer
        self.guesses = set()
        self.winner = None
        for index, item in enumerate(choices):
            button = discord.ui.Button(label=item["title"][:38], row=index, style=discord.ButtonStyle.primary)
            button.callback = self.guess(index)
            self.add_item(button)

    def guess(self, index):
        async def handle(interaction):
            uid = interaction.user.id
            if not self.player.can_control(interaction.user):
                reply = SAME_CHANNEL
            elif self.is_finished():
                reply = "퀴즈가 끝났어요."
            elif uid in self.guesses:
                reply = "한 번만 답할 수 있어요."
            else:
                self.guesses.add(uid)
                if index == self.answer:
                    self.winner = uid
                    self.stop()
                    reply = "🎉 정답!"
                else:
                    reply = "아쉬워요. 다음 문제에 도전해 보세요."
            await interaction.response.send_message(reply, ephemeral=True)
        return handle


async def play_quiz(ctx, player, items):
    choices = random.sample(items, 3)
    answer = random.randrange(3)
    track = choices[answer]
    mixer = player.mixer
    try:
        info = await asyncio.wait_for(asyncio.to_thread(extract_stream, track["url"]), 20)
        if not player.can_control(ctx.author) or player.current or player.queue:
            await ctx.send("음성 채널이나 재생 상태가 바뀌어 퀴즈를 취소했어요.")
            return
        layer = mixer.add(stream_source(info, limit=15), asyncio.get_running_loop())
    except Exception as exc:
        log.warning("퀴즈 음원 준비 실패 %s", type(exc).__name__)
        await ctx.send("퀴즈 음원을 불러오지 못했어요. 다른 곡으로 다시 시도해 주세요.")
        return
    view = QuizView(player, choices, answer)
    try:
        async with asyncio.timeout(10):
            while not layer.played_frames and not layer.finished.is_set():
                await asyncio.sleep(0.05)
        if not layer.played_frames:
            await ctx.send("퀴즈 음원이 재생되지 않았어요.")
            return
        message = await ctx.send("🎧 **이 곡의 제목은?**  ·  15초 안에 한 번만 선택하세요.", view=view)
        try:
            await asyncio.wait_for(view.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass
    except asyncio.TimeoutError:
        await ctx.send("음원 준비 시간이 초과됐어요.")
        return
    finally:
        view.stop()
        mixer.remove(layer)
    result = f"🎵 정답  ·  **{_queue_text(track['title'], 150)}**"
    if view.winner:
        result += f"\n🏆 <@{view.winner}> 승리!"
        result += badge_notice(await award(ctx.bot, ctx.guild.id, view.winner, "quiz"))
    else:
        result += "\n정답자가 없었어요."
    await message.edit(content=result, view=None)
