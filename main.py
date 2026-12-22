"""MelonSoda 디스코드 봇 진입점."""

from __future__ import annotations

import asyncio
from importlib.metadata import PackageNotFoundError, version
import logging
import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

from keep_alive import start_web_server
from utils.storage import create_storage

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Keep routine HTTP/gateway traffic out of the application's operational logs.
logging.getLogger("discord").setLevel(logging.WARNING)
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
log = logging.getLogger("melonsoda")

PREFIX = "ㅁ"
EMBED_COLOR = 0xB7D980  # 멜론소다 민트색


class MelonSoda(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True          # 입장/퇴장 이벤트 (개발자 포털에서 활성화 필요)
        intents.message_content = True  # 접두사 명령어 (개발자 포털에서 활성화 필요)
        super().__init__(
            command_prefix=PREFIX,
            intents=intents,
            help_command=None,
            case_insensitive=True,
            max_messages=5000,  # 수정/삭제 로그용 메시지 캐시
            activity=discord.Game(name="/도움"),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.storage = create_storage()
        self.embed_color = EMBED_COLOR
        self._web_runner = None

    async def setup_hook(self) -> None:
        self._web_runner = await start_web_server(self)
        try:
            await self.storage.ensure_indexes()
        except Exception as exc:
            log.warning("어록 인덱스 확인 실패 (%s)", type(exc).__name__)
        for ext in ("cogs.welcome", "cogs.gif", "cogs.user_info", "cogs.general", "cogs.games", "cogs.music", "cogs.library", "cogs.tts", "cogs.moderation", "cogs.logging_cog", "cogs.hanyeong", "cogs.rolemenu", "cogs.settings", "cogs.recaps"):
            await self.load_extension(ext)
            log.info("확장 로드: %s", ext)
        synced = await self.tree.sync()
        log.info("슬래시 명령어 동기화: %d개", len(synced))

    async def on_ready(self) -> None:
        log.info("로그인 완료: %s (ID %s) / 서버 %d개", self.user, self.user.id, len(self.guilds))
        try:
            davey_version = version("davey")
        except PackageNotFoundError:
            davey_version = "missing"
        log.info(
            "음성 라이브러리 버전 discord.py=%s davey=%s",
            discord.__version__,
            davey_version,
        )

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        error = getattr(error, "original", error)
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.MissingPermissions):
            perms = ", ".join(error.missing_permissions)
            msg = f"❌ 이 명령어를 쓸 권한이 없어요. (필요 권한: `{perms}`)"
        elif isinstance(error, commands.BotMissingPermissions):
            perms = ", ".join(error.missing_permissions)
            msg = f"❌ 봇에게 권한이 없어요. (필요 권한: `{perms}`)"
        elif isinstance(error, commands.MemberNotFound):
            msg = "❌ 해당 멤버를 찾을 수 없어요."
        elif isinstance(error, discord.Forbidden):
            msg = "❌ 봇 권한이 부족해 처리할 수 없어요. 봇 역할 순서와 권한을 확인해 주세요."
        elif isinstance(error, commands.NoPrivateMessage):
            msg = "❌ 이 명령어는 서버에서만 쓸 수 있어요."
        elif isinstance(error, commands.CheckFailure):
            msg = str(error) or "❌ 이 명령어를 사용할 수 없어요."
        elif isinstance(error, commands.MissingRequiredArgument):
            msg = f"❌ 빠진 값이 있어요: `{error.param.name}`\n`{PREFIX}도움` 으로 사용법을 확인하세요."
        elif isinstance(error, (commands.ChannelNotFound, commands.BadArgument)):
            msg = f"❌ 입력값이 올바르지 않아요: {error}"
        elif isinstance(error, commands.CommandOnCooldown):
            msg = f"⏳ 잠시 후 다시 시도해 주세요. ({error.retry_after:.1f}초)"
        elif isinstance(error, discord.HTTPException):
            # Keep the response body out of logs; rate-limit headers are enough
            # to distinguish global, route, and shared resource limits.
            headers = getattr(error.response, "headers", {})
            log.error(
                "Discord HTTP 오류 command=%s guild=%s channel=%s status=%s code=%s "
                "retry_after=%s scope=%s global=%s limit=%s remaining=%s reset_after=%s",
                ctx.command.qualified_name if ctx.command else "unknown",
                ctx.guild.id if ctx.guild else "dm",
                ctx.channel.id,
                error.status,
                error.code,
                getattr(error, "retry_after", None),
                headers.get("X-RateLimit-Scope"),
                headers.get("X-RateLimit-Global"),
                headers.get("X-RateLimit-Limit"),
                headers.get("X-RateLimit-Remaining"),
                headers.get("X-RateLimit-Reset-After"),
            )
            msg = "⚠️ Discord API 요청이 일시적으로 제한됐어요. 잠시 후 다시 시도해 주세요." if error.status == 429 else "⚠️ Discord API 요청 처리 중 오류가 발생했어요."
        elif type(error).__module__.startswith("pymongo"):
            # Driver exception messages can contain connection details. Keep the
            # type for diagnosis without writing the raw message or traceback.
            log.error("DB 오류 (exception_type=%s)", type(error).__name__)
            msg = "⚠️ 설정 저장소(MongoDB)에 연결하지 못했어요. 봇 관리자는 `MONGODB_URI` 를 확인해 주세요."
        else:
            log.error(
                "명령어 오류 command=%s guild=%s channel=%s",
                ctx.command.qualified_name if ctx.command else "unknown",
                ctx.guild.id if ctx.guild else "dm",
                ctx.channel.id,
                exc_info=(type(error), error, error.__traceback__),
            )
            msg = "⚠️ 처리 중 오류가 발생했어요."
        try:
            await ctx.reply(msg, mention_author=False, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        # Let the music cog finish outstanding monthly writes before closing MongoDB.
        try:
            if self._web_runner:
                await self._web_runner.cleanup()
            await super().close()
        finally:
            await self.storage.close()


async def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("환경변수 DISCORD_TOKEN 이 설정되지 않았습니다.")
    bot = MelonSoda()
    async with bot:
        await bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
