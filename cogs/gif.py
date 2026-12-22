"""ㅁ움짤 : 이미지를 GIF 로 변환해 사용자 프로필/닉네임과 함께 임베드로 출력."""

from __future__ import annotations

import asyncio
import io
import re

import aiohttp
import discord
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footer
from PIL import Image, ImageSequence, UnidentifiedImageError

MAX_DOWNLOAD = 25 * 1024 * 1024        # 원본 최대 25MB
MAX_FRAMES = 300                        # 너무 긴 애니메이션 방지
SIZE_STEPS = (512, 400, 320, 240, 160)  # 용량 초과 시 점점 줄여서 재시도
URL_RE = re.compile(r"^<?(https?://\S+?)>?$")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".apng")


class ConvertError(Exception):
    pass


def _load_frames(data: bytes) -> tuple[list[Image.Image], list[int]]:
    try:
        src = Image.open(io.BytesIO(data))
    except UnidentifiedImageError as e:
        raise ConvertError("이미지 파일이 아니거나 지원하지 않는 형식이에요.") from e

    frames: list[Image.Image] = []
    durations: list[int] = []
    default_dur = src.info.get("duration") or 100
    for frame in ImageSequence.Iterator(src):
        frames.append(frame.convert("RGBA"))
        durations.append(int(frame.info.get("duration") or default_dur))
        if len(frames) >= MAX_FRAMES:
            break
    if not frames:
        raise ConvertError("이미지에서 프레임을 읽지 못했어요.")
    # 너무 빠른 프레임(0~10ms)은 브라우저/디스코드에서 느리게 재생되므로 보정
    durations = [d if d >= 20 else 100 for d in durations]
    return frames, durations


def _encode(frames: list[Image.Image], durations: list[int], max_side: int, step: int) -> bytes:
    picked = frames[::step]
    picked_dur = [sum(durations[i:i + step]) for i in range(0, len(durations), step)]
    resized = []
    for f in picked:
        f = f.copy()
        f.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        resized.append(f)
    buf = io.BytesIO()
    resized[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=resized[1:],
        duration=picked_dur if len(resized) > 1 else picked_dur[0],
        loop=0,
        disposal=2,
        optimize=True,
    )
    return buf.getvalue()


def convert_to_gif(data: bytes, size_limit: int) -> tuple[bytes, int, int]:
    """(gif 바이트, 프레임 수, 최대 변 길이) 반환. 용량 제한을 맞출 때까지 크기/프레임을 줄인다."""
    frames, durations = _load_frames(data)
    for step in (1, 2, 3):
        for side in SIZE_STEPS:
            out = _encode(frames, durations, side, step)
            if len(out) <= size_limit:
                return out, len(frames[::step]), side
    raise ConvertError("변환된 GIF 가 디스코드 업로드 용량을 초과해요. 더 짧거나 작은 이미지를 써주세요.")


def mirror_image(data: bytes, direction: str) -> bytes:
    """원본을 유지하고 지정한 쪽에 반사 이미지를 붙여 PNG로 반환한다."""
    try:
        with Image.open(io.BytesIO(data)) as src:
            src.seek(0)
            original = src.convert("RGBA")
    except (UnidentifiedImageError, OSError) as e:
        raise ConvertError("이미지 파일이 아니거나 지원하지 않는 형식이에요.") from e

    width, height = original.size
    if width * 2 > 12000 or height * 2 > 12000:
        raise ConvertError("이미지가 너무 커서 처리할 수 없어요.")
    if direction in ("위", "아래"):
        reflected = original.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        result = Image.new("RGBA", (width, height * 2))
        result.paste(reflected if direction == "위" else original, (0, 0))
        result.paste(original if direction == "위" else reflected, (0, height))
    else:
        reflected = original.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        result = Image.new("RGBA", (width * 2, height))
        result.paste(reflected if direction == "왼쪽" else original, (0, 0))
        result.paste(original if direction == "왼쪽" else reflected, (width, 0))
    buf = io.BytesIO()
    result.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


class Gif(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None

    async def cog_load(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))

    async def cog_unload(self) -> None:
        if self.session:
            await self.session.close()

    async def _download(self, url: str) -> bytes:
        assert self.session
        try:
            async with self.session.get(url) as resp:
                if resp.status != 200:
                    raise ConvertError(f"이미지를 받아오지 못했어요. (HTTP {resp.status})")
                if (resp.content_length or 0) > MAX_DOWNLOAD:
                    raise ConvertError("이미지가 너무 커요. (최대 25MB)")
                data = bytearray()
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    data.extend(chunk)
                    if len(data) > MAX_DOWNLOAD:
                        raise ConvertError("이미지가 너무 커요. (최대 25MB)")
                return bytes(data)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise ConvertError("이미지 다운로드 중 오류가 발생했어요.") from e

    @staticmethod
    def _is_image(att: discord.Attachment) -> bool:
        return (att.content_type or "").startswith("image/") or att.filename.lower().endswith(IMAGE_EXTS)

    @classmethod
    def _image_from_message(cls, msg: discord.Message) -> str | None:
        for att in msg.attachments:
            if cls._is_image(att):
                return att.url
        for emb in msg.embeds:
            if emb.image and emb.image.url:
                return emb.image.url
            if emb.thumbnail and emb.thumbnail.url:
                return emb.thumbnail.url
        return None

    async def _find_source(self, ctx: commands.Context, args: str, image: discord.Attachment | None) -> tuple[str | None, str]:
        """(이미지 URL, 캡션) 반환. 우선순위: 첨부파일 → 인자 URL → 커스텀 이모지 → 답장한 메시지."""
        caption_parts: list[str] = []
        if image and ctx.interaction:
            if not self._is_image(image):
                return None, ""
            url = image.url
        else:
            url = self._image_from_message(ctx.message) if ctx.message.attachments else None

        for token in args.split():
            m = URL_RE.match(token)
            if m and url is None:
                url = m.group(1)
                continue
            if url is None:
                try:
                    emoji = await commands.PartialEmojiConverter().convert(ctx, token)
                    url = emoji.url
                    continue
                except commands.BadArgument:
                    pass
            caption_parts.append(token)

        if url is None and ctx.message.reference and ctx.message.reference.message_id:
            ref = ctx.message.reference.resolved
            if not isinstance(ref, discord.Message):
                try:
                    ref = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                except discord.HTTPException:
                    ref = None
            if isinstance(ref, discord.Message):
                url = self._image_from_message(ref)

        return url, " ".join(caption_parts)

    @commands.hybrid_command(name="움짤", description="첨부 이미지나 링크를 GIF로 변환해요", aliases=["gif", "짤"])
    @discord.app_commands.describe(image="변환할 이미지", args="캡션, 이미지 링크 또는 커스텀 이모지")
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def make_gif(self, ctx: commands.Context, image: discord.Attachment | None = None, *, args: str = ""):
        """ㅁ움짤 [이미지 첨부 | 이미지 URL | 커스텀 이모지 | 이미지에 답장] [캡션]"""
        url, caption = await self._find_source(ctx, args, image)
        if not url and ctx.interaction:
            await ctx.send("이미지 파일을 첨부하거나 이미지 링크 또는 커스텀 이모지를 입력해 주세요.", ephemeral=True)
            return
        if not url:
            await ctx.reply(
                "🖼️ 이미지를 같이 보내주세요!\n"
                "• `ㅁ움짤` + 이미지 첨부\n• `ㅁ움짤 <이미지 URL>`\n"
                "• `ㅁ움짤 :커스텀이모지:`\n• 이미지 메시지에 답장하며 `ㅁ움짤`",
                mention_author=False,
            )
            return

        size_limit = (ctx.guild.filesize_limit if ctx.guild else 10 * 1024 * 1024) - 256 * 1024

        async with ctx.typing():
            try:
                data = await self._download(url)
                gif_bytes, frame_count, side = await asyncio.to_thread(convert_to_gif, data, size_limit)
            except ConvertError as e:
                await ctx.reply(f"❌ {e}", mention_author=False)
                return

        author = ctx.author
        embed = discord.Embed(description=caption or None, color=self.bot.embed_color)
        embed.set_image(url="attachment://melonsoda.gif")
        set_command_footer(embed, author)

        file = discord.File(io.BytesIO(gif_bytes), filename="melonsoda.gif")
        await ctx.send(embed=embed, file=file)

        await delete_command(ctx)

    @commands.hybrid_command(name="거울", description="이미지를 선택한 방향으로 반사해 붙여요", aliases=["mirror"])
    @discord.app_commands.describe(image="반사할 이미지", args="이미지 링크 또는 커스텀 이모지", direction="반사할 방향")
    @discord.app_commands.choices(direction=[discord.app_commands.Choice(name=v, value=v) for v in ['위', '아래', '왼쪽', '오른쪽']])
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def make_mirror(self, ctx: commands.Context, direction: str, image: discord.Attachment | None = None, *, args: str = ""):
        """ㅁ거울 <위|아래|왼쪽|오른쪽> [이미지 URL/첨부/답장]"""
        direction = direction.strip().lower()
        directions = {"위쪽": "위", "아래쪽": "아래", "좌": "왼쪽", "우": "오른쪽"}
        direction = directions.get(direction, direction)
        if direction not in ("위", "아래", "왼쪽", "오른쪽"):
            await ctx.reply("사용법: `ㅁ거울 위|아래|왼쪽|오른쪽` (이미지를 첨부하거나 이미지 메시지에 답장하세요)", mention_author=False)
            return

        url, _ = await self._find_source(ctx, args, image)
        if not url and ctx.interaction:
            await ctx.send("이미지 파일을 첨부하거나 이미지 링크 또는 커스텀 이모지를 입력해 주세요.", ephemeral=True)
            return
        if not url:
            await ctx.reply("🖼️ 이미지를 첨부하거나 URL을 입력하고, 이미지 메시지에 답장해 주세요.", mention_author=False)
            return
        limit = (ctx.guild.filesize_limit if ctx.guild else 10 * 1024 * 1024) - 256 * 1024
        async with ctx.typing():
            try:
                data = await self._download(url)
                png_bytes = await asyncio.to_thread(mirror_image, data, direction)
                if len(png_bytes) > limit:
                    raise ConvertError("결과 이미지가 디스코드 업로드 용량을 초과해요.")
            except ConvertError as e:
                await ctx.reply(f"❌ {e}", mention_author=False)
                return
        await ctx.send(file=discord.File(io.BytesIO(png_bytes), filename="melonsoda-mirror.png"))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Gif(bot))
