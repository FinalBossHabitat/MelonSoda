"""끝말잇기와 타자 연습."""

from __future__ import annotations

import asyncio
import heapq
import logging
import random
import time
from pathlib import Path

import discord
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footer

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ZERO_WIDTH_SPACE = "\u200b"
WORD_GAME_TIMEOUT = 3 * 60
log = logging.getLogger("frenchtoast.games")

def _initial_variants(syllable: str) -> set[str]:
    """Return syllables connected by the Korean initial-sound rule (두음법칙)."""
    if not syllable or not (0xAC00 <= ord(syllable) <= 0xD7A3):
        return {syllable}
    code = ord(syllable) - 0xAC00
    initial, rest = divmod(code, 588)
    vowel, final = divmod(rest, 28)
    # ㄴ/ㄹ change to ㅇ before 이, 야, 여, 요, 유; ㄹ also does so before
    # 얘, 예. Elsewhere ㄹ changes to ㄴ. Keep both directions available.
    allowed_to_ieung = {2, 3, 6, 7, 12, 17, 20}
    initials = {initial}
    if initial == 5:  # ㄹ
        initials.add(2)  # ㄹ → ㄴ
        if vowel in allowed_to_ieung:
            initials.add(11)  # ㅇ
    elif initial == 2 and vowel in {6, 7, 12, 17, 20}:
        initials.add(11)  # ㄴ → ㅇ
    variants = {chr(0xAC00 + onset * 588 + vowel * 28 + final) for onset in initials}
    # Invert the mapping too: a final ㄴ/ㅇ may link to the corresponding ㄹ/ㄴ word.
    if initial == 11 and vowel in allowed_to_ieung:
        variants.add(chr(0xAC00 + 5 * 588 + vowel * 28 + final))
    if initial == 11 and vowel in {6, 7, 12, 17, 20}:
        variants.add(chr(0xAC00 + 2 * 588 + vowel * 28 + final))
    if initial == 2 and vowel not in allowed_to_ieung:
        variants.add(chr(0xAC00 + 5 * 588 + vowel * 28 + final))
    return variants


def _can_follow(last: str, word: str) -> bool:
    return len(last) > 0 and len(word) > 0 and word[0] in _initial_variants(last[-1])


def _load_lines(filename: str) -> list[str]:
    try:
        return [line.strip() for line in (DATA_DIR / filename).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _load_combo_edges(filename: str) -> list[tuple[str, str]]:
    edges: list[tuple[str, str]] = []
    try:
        lines = (DATA_DIR / filename).read_text(encoding="utf-8").splitlines()
    except OSError:
        return edges
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#") or ">" not in line:
            continue
        source, target = (part.strip() for part in line.split(">", 1))
        if source and target:
            edges.append((source, target))
    return edges


def _phoneme_count(text: str) -> int:
    count = 0
    for char in text:
        code = ord(char) - 0xAC00
        if 0 <= code < 11172:
            _, remainder = divmod(code, 28)
            count += 2 if remainder == 0 else 3
        else:
            count += 1
    return count


def _accuracy(expected: str, actual: str) -> float:
    # OliveToast 방식과 같이 두 문장의 최장 공통 부분열을 기준으로 정확도를 계산한다.
    previous = [0] * (len(actual) + 1)
    for left in expected:
        current = [0]
        for index, right in enumerate(actual, start=1):
            current.append(previous[index - 1] + 1 if left == right else max(previous[index], current[-1]))
        previous = current
    return previous[-1] / max(len(expected), len(actual), 1) * 100


def _typing_prompt(sentence: str) -> str:
    """Add invisible characters so copying the displayed prompt carries them into the answer."""
    return ZERO_WIDTH_SPACE.join(sentence)


class WordLobby(discord.ui.View):
    def __init__(self, cog: "Games", channel_id: int, owner_id: int) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.channel_id = channel_id
        self.owner_id = owner_id
        self.players = [owner_id]
        self.message: discord.Message | None = None

    async def on_timeout(self) -> None:
        if self.cog.word_games.get(self.channel_id, {}).get("view") is self:
            self.cog.word_games.pop(self.channel_id, None)
            if self.message:
                try:
                    await self.message.edit(content="참가 모집 시간이 지나 끝말잇기를 취소했어요.", view=None)
                except discord.HTTPException:
                    pass

    @discord.ui.button(label="참가하기", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id in self.players:
            if interaction.user.id == self.owner_id:
                await interaction.response.send_message("주최자는 참가를 취소할 수 없어요.", ephemeral=True)
                return
            self.players.remove(interaction.user.id)
            notice = "참가를 취소했어요."
        else:
            self.players.append(interaction.user.id)
            notice = "게임에 참가했어요."
        await interaction.response.send_message(notice, ephemeral=True)
        await self._refresh(interaction)

    @discord.ui.button(label="게임 시작", style=discord.ButtonStyle.success)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("주최자만 게임을 시작할 수 있어요.", ephemeral=True)
            return
        if self.channel_id not in self.cog.word_games:
            await interaction.response.send_message("게임을 찾을 수 없어요.", ephemeral=True)
            return
        await interaction.response.defer()
        await self.cog._start_word_game(interaction.channel, self)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("주최자만 게임을 취소할 수 있어요.", ephemeral=True)
            return
        self.cog.word_games.pop(self.channel_id, None)
        self.stop()
        await interaction.response.edit_message(content="끝말잇기 참가 모집을 취소했어요.", embed=None, view=None)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        mentions = " ".join(f"<@{user_id}>" for user_id in self.players)
        await interaction.message.edit(content=f"끝말잇기 참가자를 모집 중이에요.\n현재 참가자: {mentions}", view=self)


class Games(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.words = set(_load_lines("korean_words.txt"))
        self.words_by_first: dict[str, list[str]] = {}
        for word in self.words:
            if len(word) >= 2:
                self.words_by_first.setdefault(word[0], []).append(word)
        # Index legal bot candidates by the previous word's final syllable.
        # Search visits many positions, so rebuilding this union from the whole
        # dictionary at every node is prohibitively expensive.
        self.bot_words = [
            word for word in self.words
            if len(word) >= 2
            and any(self.words_by_first.get(first) for first in _initial_variants(word[-1]))
        ]
        self.bot_words_by_first: dict[str, list[str]] = {}
        for word in self.bot_words:
            self.bot_words_by_first.setdefault(word[0], []).append(word)
        self.bot_follower_counts = {
            word: sum(len(self.words_by_first.get(first, ()))
                      for first in _initial_variants(word[-1]))
            for word in self.bot_words
        }
        # Reuse the precomputed list when starting or restarting a chain.
        self.starter_words = self.bot_words
        self.combo_next: dict[str, list[str]] = {}
        for source, target in _load_combo_edges("word_combos.txt"):
            if source in self.words and target in self.words and _can_follow(source, target):
                self.combo_next.setdefault(source, []).append(target)
        # Combo priority is an ordering hint, so calculate a cheap static
        # reachability score once instead of walking combo paths at every node.
        combo_words = set(self.combo_next)
        combo_words.update(target for targets in self.combo_next.values() for target in targets)
        self.combo_reach_scores: dict[str, int] = {}
        for source in combo_words:
            reached: set[str] = set()
            pending = list(self.combo_next.get(source, ()))
            while pending:
                target = pending.pop()
                if target in reached or self.bot_follower_counts.get(target, 0) == 0:
                    continue
                reached.add(target)
                pending.extend(self.combo_next.get(target, ()))
            self.combo_reach_scores[source] = len(reached)

        self.bot_rank_keys: dict[str, tuple[int, int, int, str]] = {}
        for word in self.bot_words:
            count = self.bot_follower_counts.get(word, 0)
            self.bot_rank_keys[word] = (
                0 if count == 0 else 1,
                -self.combo_reach_scores.get(word, 0),
                count,
                word,
            )
        self.bot_words_ranked = sorted(self.bot_words, key=self.bot_rank_keys.__getitem__)
        self.bot_words_by_first_ranked: dict[str, list[str]] = {}
        for word in self.bot_words_ranked:
            self.bot_words_by_first_ranked.setdefault(word[0], []).append(word)
        self.sentences = _load_lines("korean_sentences.txt")
        self.word_games: dict[int, dict[str, object]] = {}
        self.typing_games: dict[int, dict[str, object]] = {}

    @commands.command(name="끝말잇기")
    async def start_word_game(self, ctx: commands.Context) -> None:
        if ctx.channel.id in self.word_games:
            await ctx.reply("이 채널에서 진행 중인 끝말잇기가 있어요.", mention_author=False)
            return
        if not self.words:
            await ctx.reply("단어 목록을 읽지 못했어요.", mention_author=False)
            return
        view = WordLobby(self, ctx.channel.id, ctx.author.id)
        self.word_games[ctx.channel.id] = {"lobby": True}
        view.message = await ctx.reply(f"끝말잇기 참가자를 모집 중이에요.\n현재 참가자: {ctx.author.mention}", view=view, mention_author=False)

    async def _start_word_game(self, channel: discord.abc.Messageable, view: WordLobby) -> None:
        if len(view.players) == 1:
            players = [view.players[0], self.bot.user.id if self.bot.user else 0]
            bot_player = players[1]
        else:
            players = list(view.players)
            bot_player = None
        word = random.choice(self.starter_words or tuple(self.words))
        game: dict[str, object] = {
            "players": players, "all_players": list(players), "eliminated": set(), "winner": None,
            "bot_player": bot_player, "turn": 0,
            "used": {word}, "words": [word], "last": word,
            "turn_started": time.monotonic(), "turn_deadline": time.time() + 30,
            "remaining": {player: 30 for player in players},
            "view": view, "message": None,
            "status": f"시작 시간: <t:{int(time.time())}:R> · 주제어를 확인하고 바로 시작해 주세요.",
        }
        self.word_games[view.channel_id] = game
        log.info(
            "word_game_started channel=%s players=%d bot=%s",
            view.channel_id, len(players), bot_player is not None,
        )
        view.stop()
        if view.message:
            await view.message.edit(content="끝말잇기를 시작했어요!", view=None)
        game["message"] = await channel.send(embed=self._word_embed(game))
        game.pop("status", None)
        game["turn_started"] = time.monotonic()
        game["turn_deadline"] = time.time() + 30
        await self._refresh_word_embed(game)
        asyncio.create_task(self._expire_turn(channel, view.channel_id, game, 0, 30))
        asyncio.create_task(self._expire_word_game(channel, view.channel_id, game))

    async def _expire_word_game(
        self, channel: discord.abc.Messageable, channel_id: int,
        game: dict[str, object],
    ) -> None:
        """Release the channel and close the game three minutes after it starts."""
        await asyncio.sleep(WORD_GAME_TIMEOUT)
        if self.word_games.get(channel_id) is not game:
            return
        self.word_games.pop(channel_id, None)
        game["status"] = "게임 시간이 3분 지나 끝말잇기를 종료했어요. 새 게임을 시작할 수 있어요."
        log.info("word_game_finished channel=%s reason=game_timeout", channel_id)
        try:
            await self._refresh_word_embed(game)
        except discord.HTTPException:
            log.info("word_game_timeout_message_update_failed channel=%s", channel_id)

    def _word_embed(self, game: dict[str, object]) -> discord.Embed:
        players = game["players"]
        turn_index = int(game["turn"])
        current_player = players[turn_index]
        remaining = game["remaining"]
        rows = []
        eliminated = game.get("eliminated", set())
        winner = game.get("winner")
        for player in game.get("all_players", players):
            marker = "☠️ " if player in eliminated else ":tada: " if player == winner else ""
            if winner is not None:
                rows.append(f"{marker}<@{player}>")
            elif player == current_player:
                deadline = int(game["turn_deadline"])
                rows.append(f"{marker}<@{player}> 남은 시간: <t:{deadline}:R> <")
            elif player not in eliminated:
                rows.append(f"{marker}<@{player}> 남은 시간: {remaining[player]:.1f}초")
            else:
                rows.append(f"{marker}<@{player}>")
        words = game["words"]
        visible_words = words[-70:]
        lines: list[str] = []
        line_words: list[str] = []
        for item in visible_words:
            if item == "\n":
                if line_words:
                    lines.append(" → ".join(line_words))
                    line_words = []
            else:
                line_words.append(item)
        if line_words:
            lines.append(" → ".join(line_words))
        chain = "\n".join(lines)
        if len(words) > 70:
            chain = "…\n" + chain
        status = str(game.get("status", ""))
        description = "\n".join(rows)
        if status:
            description += f"\n\n{status}"
        embed = discord.Embed(title="끝말잇기", description=description, color=self.bot.embed_color)
        embed.add_field(name="단어", value=chain[-1024:], inline=False)
        footer = ""
        if game.get("delete_failed"):
            footer = f"{footer} · " if footer else ""
            footer += "입력 메시지를 지우려면 봇에 메시지 관리 권한을 주세요."
        if footer:
            embed.set_footer(text=footer)
        return embed

    async def _refresh_word_embed(self, game: dict[str, object]) -> None:
        message = game.get("message")
        if message:
            await message.edit(embed=self._word_embed(game))

    def _available_followers(self, word: str, used: set[str]) -> list[str]:
        return [candidate for first in _initial_variants(word[-1])
                for candidate in self.words_by_first.get(first, [])
                if candidate not in used and candidate != word]

    def _available_follower_count(self, word: str, used: set[str]) -> int:
        firsts = _initial_variants(word[-1])
        total = sum(len(self.words_by_first.get(first, ())) for first in firsts)
        # The dictionary is much larger than a single game's history. Count
        # unavailable words from `used` instead of rescanning every candidate
        # in the relevant dictionary buckets at every search node.
        unavailable = sum(1 for candidate in used if candidate and candidate[0] in firsts)
        if word not in used and word[0] in firsts:
            unavailable += 1  # the game never permits a word to follow itself
        return max(0, total - unavailable)

    def _choose_starter(self, used: set[str]) -> str | None:
        candidates = self.starter_words
        # In normal play a random sample finds a usable starter quickly. The
        # exhaustive fallback preserves correctness near the end of a game.
        sample_size = min(64, len(candidates))
        for candidate in random.sample(candidates, sample_size):
            if candidate not in used and self._available_follower_count(candidate, used | {candidate}):
                return candidate
        for candidate in candidates:
            if candidate not in used and self._available_follower_count(candidate, used | {candidate}):
                return candidate
        return None

    def _bot_moves(self, last: str, used: set[str], restarting: bool) -> list[str]:
        if restarting:
            candidates = self.bot_words
        else:
            candidates = {
                candidate
                for first in _initial_variants(last[-1])
                for candidate in self.bot_words_by_first.get(first, ())
            }
        # The game rejects dictionary-level one-shot words as input, so the bot
        # must not choose them either. A move can still become a winning trap
        # when all of its dictionary continuations have already been used.
        return [candidate for candidate in candidates if candidate not in used]

    def _ranked_bot_moves(
        self, last: str, used: set[str], restarting: bool, limit: int,
    ) -> tuple[list[str], int]:
        """Take the best available moves from pre-ranked dictionary buckets."""
        if restarting:
            buckets = [self.bot_words_ranked]
        else:
            buckets = [
                self.bot_words_by_first_ranked[first]
                for first in _initial_variants(last[-1])
                if first in self.bot_words_by_first_ranked
            ]
        if not buckets:
            return [], 0

        candidates = heapq.merge(*buckets, key=self.bot_rank_keys.__getitem__)
        moves: list[str] = []
        inspected = 0
        for candidate in candidates:
            inspected += 1
            if candidate not in used:
                moves.append(candidate)
                if len(moves) >= limit:
                    break
        return moves, inspected

    def _choose_bot_word(self, last: str, used: set[str], restarting: bool) -> str | None:
        search_started = time.perf_counter()
        node_budget = 1_000
        root_width = 24
        branch_width = 8
        search_depths = (2, 4, 6, 8)
        mate = 10_000
        nodes = 0
        cache: dict[tuple[str, frozenset[str], int], int] = {}
        search_cache_hits = 0
        move_generation_calls = 0
        generated_candidates = 0
        candidate_selection_seconds = 0.0
        depth_stats: list[str] = []

        def ordered_moves(position: str, unavailable: set[str], reset: bool, width: int) -> list[str]:
            nonlocal move_generation_calls, generated_candidates
            nonlocal candidate_selection_seconds
            generation_started = time.perf_counter()
            moves, inspected = self._ranked_bot_moves(position, unavailable, reset, width)
            move_generation_calls += 1
            generated_candidates += inspected
            candidate_selection_seconds += time.perf_counter() - generation_started
            return moves

        def search(position: str, unavailable: set[str], depth: int, alpha: int, beta: int) -> int:
            nonlocal nodes, search_cache_hits
            nodes += 1
            if nodes >= node_budget:
                return 0
            key = (position, frozenset(unavailable), depth)
            if key in cache:
                search_cache_hits += 1
                return cache[key]
            moves = ordered_moves(position, unavailable, False, branch_width)
            if not moves:
                return -mate
            if depth <= 0:
                # At the horizon, favor positions with fewer legal replies.
                value = max(-100, -min(100, len(moves)))
                return value
            best = -mate
            for move in moves:
                next_used = unavailable | {move}
                if self._available_follower_count(move, next_used) == 0:
                    value = mate - depth
                else:
                    value = -search(move, next_used, depth - 1, -beta, -alpha)
                best = max(best, value)
                alpha = max(alpha, value)
                if alpha >= beta or nodes >= node_budget:
                    break
            cache[key] = best
            return best

        root_selection_started = time.perf_counter()
        moves, inspected = self._ranked_bot_moves(last, used, restarting, root_width)
        candidate_selection_seconds += time.perf_counter() - root_selection_started
        move_generation_calls += 1
        generated_candidates += inspected
        if not moves:
            log.debug(
                "word_bot_search_stats elapsed=%.3f nodes=%d/%d cache_hits=%d "
                "candidates_inspected=%d move_generation_calls=%d selection=%.3f depths=none result=none",
                time.perf_counter() - search_started, nodes, node_budget,
                search_cache_hits, generated_candidates, move_generation_calls, candidate_selection_seconds,
            )
            return None
        best_move = moves[0]
        for target_depth in search_depths:
            depth_started = time.perf_counter()
            depth_nodes_before = nodes
            depth_best_move = best_move
            depth_best_value = -mate - 1
            alpha = -mate - 1
            complete = True
            for move in moves:
                if nodes >= node_budget:
                    complete = False
                    break
                next_used = used | {move}
                if self._available_follower_count(move, next_used) == 0:
                    value = mate
                else:
                    # Curated combo reach orders moves; deeper passes can follow
                    # those lines while completed shallow results remain usable.
                    value = -search(move, next_used, target_depth - 1, -mate, -alpha)
                if value > depth_best_value:
                    depth_best_value, depth_best_move = value, move
                alpha = max(alpha, value)
            if complete:
                best_move = depth_best_move
                depth_stats.append(f"{target_depth}:ok:{nodes - depth_nodes_before}")
            else:
                depth_stats.append(f"{target_depth}:budget:{nodes - depth_nodes_before}")
            log.debug(
                "word_bot_search_depth previous=%s depth=%d nodes=%d elapsed=%.3f complete=%s",
                last, target_depth, nodes - depth_nodes_before,
                time.perf_counter() - depth_started, complete,
            )
            if not complete:
                break

        search_elapsed = time.perf_counter() - search_started
        stats_log = log.warning if nodes >= node_budget or search_elapsed >= 2.0 else log.debug
        stats_log(
            "word_bot_search_stats elapsed=%.3f nodes=%d/%d budget_hit=%s "
            "search_cache_hits=%d candidates_inspected=%d move_generation_calls=%d selection=%.3f "
            "depths=%s",
            search_elapsed, nodes, node_budget,
            nodes >= node_budget, search_cache_hits, generated_candidates, move_generation_calls,
            candidate_selection_seconds, ",".join(depth_stats),
        )
        return best_move

    async def _advance_word_turn(
        self, channel: discord.abc.Messageable, channel_id: int,
        game: dict[str, object], turn_token: int,
    ) -> bool:
        """Advance to a player with a legal move, eliminating players who have none."""
        players = game["players"]
        eliminated_this_turn: list[int] = []
        restart_word: str | None = None
        if not players:
            self.word_games.pop(channel_id, None)
            game["turn"] = 0
            await self._refresh_word_embed(game)
            return False

        game["turn"] %= len(players)
        while len(players) > 1:
            current = players[game["turn"]]
            if game.get("restart_chain"):
                starter = self._choose_starter(game["used"])
                has_move = starter is not None
                if starter:
                    game["used"].add(starter)
                    game["words"].append(starter)
                    game["last"] = starter
                    game.pop("restart_chain", None)
                    restart_word = starter
            else:
                has_move = self._available_follower_count(str(game["last"]), game["used"]) > 0
            if has_move:
                break
            players.pop(game["turn"])
            game.setdefault("eliminated", set()).add(current)
            eliminated_this_turn.append(current)
            game["words"].append("\n")
            game["restart_chain"] = True
            for player in players:
                game["remaining"][player] = min(30.0, float(game["remaining"][player]) + 5.0)
            game["turn"] %= len(players)

        if eliminated_this_turn and len(players) > 1:
            log.info(
                "word_players_eliminated channel=%s count=%d reason=no_legal_moves",
                channel_id, len(eliminated_this_turn),
            )
            game["status"] = self._elimination_status(game, eliminated_this_turn)
            if restart_word:
                game["status"] += f" · 봇이 새 시작 단어를 골랐어요: **{restart_word}**"
            await self._refresh_word_embed(game)
            await asyncio.sleep(3)
            if self.word_games.get(channel_id) is not game:
                return False
            game.pop("status", None)

        if restart_word and not eliminated_this_turn:
            game["status"] = f"봇이 새 시작 단어를 골랐어요: **{restart_word}**"

        if len(players) == 1:
            self.word_games.pop(channel_id, None)
            game["winner"] = players[0]
            game["turn"] = 0
            log.info(
                "word_game_finished channel=%s reason=no_legal_moves players_remaining=1",
                channel_id,
            )
            if eliminated_this_turn:
                game["status"] = self._elimination_status(
                    game, eliminated_this_turn, finished=True,
                )
            await self._refresh_word_embed(game)
            return False

        current = players[game["turn"]]
        remaining = float(game["remaining"][current])
        game["turn_started"] = time.monotonic()
        game["turn_deadline"] = time.time() + remaining
        game["turn_token"] = turn_token
        log.debug(
            "word_turn_start channel=%s token=%s remaining=%.3f bot=%s",
            channel_id, turn_token, remaining,
            current == game.get("bot_player"),
        )
        asyncio.create_task(self._expire_turn(channel, channel_id, game, turn_token, remaining))
        refresh_started = time.monotonic()
        await self._refresh_word_embed(game)
        refresh_elapsed = time.monotonic() - refresh_started
        if refresh_elapsed >= 2.0:
            log.warning(
                "word_turn_embed_slow channel=%s token=%s elapsed=%.3f",
                channel_id, turn_token, refresh_elapsed,
            )
        if current == game.get("bot_player"):
            asyncio.create_task(self._play_bot_turn(channel, channel_id, game, turn_token, str(game["last"])))
        return True

    async def _expire_turn(
        self,
        channel: discord.abc.Messageable,
        channel_id: int,
        game: dict[str, object],
        turn_token: int,
        delay: float,
    ) -> None:
        await asyncio.sleep(max(0, delay))
        if self.word_games.get(channel_id) is not game or game.get("turn_token", 0) != turn_token:
            return
        players = game["players"]
        loser = players.pop(game["turn"])
        game.setdefault("eliminated", set()).add(loser)
        log.info("word_player_eliminated channel=%s reason=timeout", channel_id)
        if len(players) <= 1:
            self.word_games.pop(channel_id, None)
            game["winner"] = players[0] if players else None
            game["turn"] = 0
            game["status"] = self._elimination_status(game, [loser], finished=True)
            log.info(
                "word_game_finished channel=%s reason=timeout players_remaining=%d",
                channel_id, len(players),
            )
            await self._refresh_word_embed(game)
            return
        # Reward every player still in the game when someone is eliminated.
        for player in players:
            game["remaining"][player] = min(30.0, float(game["remaining"][player]) + 5.0)
        # The next surviving player starts a fresh word chain.
        game["restart_chain"] = True
        game["words"].append("\n")
        game["turn"] %= len(players)
        game["status"] = "제한 시간 초과로 탈락했어요. 새 단어로 이어갑니다."
        game["status"] = self._elimination_status(game, [loser])
        await self._refresh_word_embed(game)
        await asyncio.sleep(3)
        if self.word_games.get(channel_id) is not game:
            return
        game.pop("status", None)
        await self._advance_word_turn(channel, channel_id, game, turn_token + 1)

    def _elimination_status(
        self, game: dict[str, object], eliminated: list[int], *, finished: bool = False,
    ) -> str:
        mention = " ".join(f"<@{user_id}> 탈락!" for user_id in eliminated)
        status = mention
        last = str(game.get("last", ""))
        if last:
            used = game.get("used", set())
            available = self._available_followers(last, used)
            if available:
                shown = available[:1]
                word_list = ", ".join(f"**{word}**" for word in shown)
                if len(available) > len(shown):
                    word_list += f" 외 {len(available) - len(shown)}개"
                status += f"\n이어갈 수 있는 단어: {word_list}"
        if not finished:
            status += f"\n남은 시간: <t:{int(time.time())}:R>"
        return status

    @commands.command(name="타자", aliases=["타자연습"])
    async def start_typing(self, ctx: commands.Context) -> None:
        if ctx.author.id in self.typing_games:
            await ctx.reply("타자 연습이 이미 진행 중이에요. 문장을 입력하거나 `ㅍ타자취소`로 취소하세요.", mention_author=False)
            return
        if not self.sentences:
            await ctx.reply("문장 자료를 읽지 못했어요.", mention_author=False)
            return
        sentence = random.choice(self.sentences)
        embed = discord.Embed(title="타자 연습", color=self.bot.embed_color)
        embed.add_field(name="제시 문장", value=f"> {_typing_prompt(sentence)}", inline=False)
        embed.add_field(name="입력한 문장", value="(입력 대기 중)", inline=False)
        embed.description = (
            "타수: \n"
            f"입력 길이: · 시작 시간: <t:{int(time.time())}:R>\n"
            "정확도: "
        )
        set_command_footer(embed, ctx.author)

        prompt_message = await ctx.send(embed=embed)
        self.typing_games[ctx.author.id] = {
            "channel": ctx.channel.id, "sentence": sentence,
            "started": time.monotonic(), "message": prompt_message,
        }
        await delete_command(ctx)

    @commands.command(name="타자취소")
    async def cancel_typing(self, ctx: commands.Context) -> None:
        if self.typing_games.pop(ctx.author.id, None) is None:
            await ctx.reply("진행 중인 타자 연습이 없어요.", mention_author=False)
            return
        await ctx.reply("타자 연습을 취소했어요.", mention_author=False)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        typing = self.typing_games.get(message.author.id)
        if typing and typing["channel"] == message.channel.id:
            if ZERO_WIDTH_SPACE in message.content:
                await message.channel.send("복붙이 감지됐어요. 문장을 직접 입력해 주세요.")
                return

            self.typing_games.pop(message.author.id, None)
            expected = str(typing["sentence"])
            elapsed = max(time.monotonic() - float(typing["started"]), 0.1)
            speed = _phoneme_count(message.content) / elapsed * 60
            accuracy = _accuracy(expected, message.content)
            embed = discord.Embed(title="타자 연습", color=self.bot.embed_color)
            embed.add_field(name="제시 문장", value=f"> {_typing_prompt(expected)}", inline=False)
            embed.add_field(name="입력한 문장", value=f"> {message.content or '(빈 문장)'}", inline=False)
            embed.description = (
                f"타수: **{speed:.0f}타/분**\n"
                f"입력 길이: **{len(message.content)}자** · 걸린 시간: **{elapsed:.2f}초**\n"
                f"정확도: **{accuracy:.2f}%**"
            )
            embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
            set_command_footer(embed, message.author)
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            prompt_message = typing.get("message")
            if prompt_message:
                await prompt_message.edit(embed=embed)
            return

        game = self.word_games.get(message.channel.id)
        if not game or game.get("lobby") or message.content.startswith(str(self.bot.command_prefix)):
            return
        players = game["players"]
        current_id = players[game["turn"]]
        if message.author.id not in players:
            return
        try:
            await message.delete()
        except discord.Forbidden:
            game["delete_failed"] = True
        except discord.HTTPException:
            pass
        if message.author.id != current_id:
            return
        word = message.content.strip().lower()
        last = str(game["last"])
        used = game["used"]
        if word not in self.words:
            game["status"] = f"'{word}'은 없는 단어에요"
            await self._refresh_word_embed(game)
            return
        restarting = bool(game.get("restart_chain"))
        if len(word) < 2 or (not restarting and not _can_follow(last, word)):
            game["status"] = f"'{last[-1]}'(으)로 시작하는 단어를 입력해 주세요."
            await self._refresh_word_embed(game)
            return
        if word in used:
            game["status"] = "이미 사용한 단어예요. 다른 단어를 입력해 주세요."
            await self._refresh_word_embed(game)
            return
        # A word that links back to itself is still playable; it is only unavailable
        # as a continuation after use, so keep it in the dictionary-level check.
        dictionary_continuations = [
            candidate
            for first in _initial_variants(word[-1])
            for candidate in self.words_by_first.get(first, [])
        ]
        continuations = [candidate for candidate in dictionary_continuations if candidate not in used]
        if not dictionary_continuations:
            game["status"] = f"'{word}'은 한방단어에요"
            await self._refresh_word_embed(game)
            return
        game.pop("status", None)
        elapsed = time.monotonic() - float(game["turn_started"])
        bonus = max(0.1, 3.0 - len(game["words"]) * 0.1)
        game["remaining"][current_id] = min(30.0, max(0.0, float(game["remaining"][current_id]) - elapsed) + bonus)
        used.add(word)
        game["words"].append(word)
        game["last"] = word
        game.pop("restart_chain", None)
        if not continuations:
            # The next player has no legal continuation and is eliminated.
            game["turn"] = (game["turn"] + 1) % len(players)
            game["status"] = "이어갈 단어가 없어 다음 차례가 탈락했어요. 새 단어로 이어갑니다."
            await self._advance_word_turn(
                message.channel, message.channel.id, game, int(game.get("turn_token", 0)) + 1,
            )
            return
        game["turn"] = (game["turn"] + 1) % len(players)
        await self._advance_word_turn(
            message.channel, message.channel.id, game, int(game.get("turn_token", 0)) + 1,
        )

    async def _play_bot_turn(
        self, channel: discord.abc.Messageable, channel_id: int,
        game: dict[str, object], turn_token: int, previous_word: str,
    ) -> None:
        # Keep a short, consistent pause for readability while avoiding the
        # old 0.6–1.2s random delay becoming the dominant part of a turn.
        scheduled_at = time.monotonic()
        await asyncio.sleep(random.uniform(0.2, 0.45))
        players = game["players"]
        if (self.word_games.get(channel_id) is not game
                or int(game.get("turn_token", 0)) != turn_token
                or players[game["turn"]] != game["bot_player"]):
            return
        bot_id = int(game["bot_player"])
        log.debug(
            "word_bot_search_start channel=%s token=%s turn_elapsed=%.3f remaining_before=%.3f",
            channel_id, turn_token,
            time.monotonic() - float(game["turn_started"]),
            float(game["remaining"][bot_id]),
        )
        remaining_at_start = float(game["remaining"][bot_id])
        used = game["used"]
        restarting = bool(game.get("restart_chain"))
        # Dictionary search can be CPU-heavy; keep the Discord event loop free.
        used_snapshot = set(used)
        reply = await asyncio.to_thread(
            self._choose_bot_word, previous_word, used_snapshot, restarting,
        )
        if (self.word_games.get(channel_id) is not game
                or int(game.get("turn_token", 0)) != turn_token
                or players[game["turn"]] != game["bot_player"]):
            log.debug(
                "word_bot_search_discarded channel=%s token=%s scheduled_elapsed=%.3f turn_elapsed=%.3f",
                channel_id, turn_token, time.monotonic() - scheduled_at,
                time.monotonic() - float(game["turn_started"]),
            )
            return
        turn_elapsed = time.monotonic() - float(game["turn_started"])
        game["remaining"][bot_id] = max(0.0, remaining_at_start - turn_elapsed)
        log.debug(
            "word_bot_search_done channel=%s token=%s scheduled_elapsed=%.3f turn_elapsed=%.3f remaining_after=%.3f",
            channel_id, turn_token, time.monotonic() - scheduled_at,
            turn_elapsed, float(game["remaining"][bot_id]),
        )
        if reply is None:
            game["status"] = "이어갈 단어가 없어 봇이 탈락했어요. 새 단어로 이어갑니다."
            await self._advance_word_turn(channel, channel_id, game, turn_token + 1)
            return
        used.add(reply)
        game["words"].append(reply)
        game["last"] = reply
        game.pop("restart_chain", None)
        game["turn"] = (game["turn"] + 1) % len(players)
        await self._advance_word_turn(channel, channel_id, game, turn_token + 1)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Games(bot))
