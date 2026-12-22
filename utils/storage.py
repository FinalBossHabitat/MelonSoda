"""서버별 설정 저장소.

- 환경변수 MONGODB_URI 가 있으면 MongoDB(Atlas 무료 티어 권장)에 저장합니다.
- 없으면 로컬 JSON 파일(data/guilds.json)에 저장합니다.

Render 무료 플랜은 디스크가 휘발성이라 재시작/재배포 시 JSON 파일이 초기화됩니다.
배포 환경에서는 반드시 MONGODB_URI 를 설정하세요.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger("melonsoda.storage")


class GuildStorage:
    def __init__(self):
        self._record_locks = [asyncio.Lock() for _ in range(64)]

    async def record(self, key: str) -> dict:
        raise NotImplementedError

    async def _replace_record(self, key: str, data: dict) -> None:
        raise NotImplementedError

    @asynccontextmanager
    async def edit_record(self, key: str):
        # Serialize read/modify/write across cogs in this bot process.
        async with self._record_locks[hash(key) % len(self._record_locks)]:
            original = await self.record(key)
            data = deepcopy(original)
            yield data
            if data != original:
                await self._replace_record(key, data)

    async def get(self, guild_id: int) -> dict[str, Any]:
        raise NotImplementedError

    async def update(self, guild_id: int, **fields: Any) -> None:
        raise NotImplementedError

    async def save_quote(self, quote: dict[str, Any]) -> None:
        raise NotImplementedError

    async def delete_quote(self, message_id: int) -> None:
        raise NotImplementedError

    async def monthly_quotes(self, guild_id: int, user_id: int, start: str, end: str) -> list[dict]:
        raise NotImplementedError

    async def get_quotes(self, guild_id: int, author_id: int, limit: int = 100) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def ensure_indexes(self) -> None:
        pass

    async def close(self) -> None:
        pass


class JsonStorage(GuildStorage):
    def __init__(self, path: str | Path = "data/guilds.json") -> None:
        super().__init__()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._quotes_path = self.path.with_name("quotes.json")
        self._data = self._load(self.path)
        self._quotes = self._load(self._quotes_path)

    def _record_path(self, key: str) -> Path:
        if not key.replace("_", "").isalnum():
            raise ValueError("Invalid record key")
        return self.path.parent / "records" / f"{key}.json"

    async def record(self, key: str) -> dict:
        return self._load(self._record_path(key)).get("data", {})

    async def _replace_record(self, key: str, data: dict) -> None:
        path = self._record_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write(path, {"data": data}, backup=False)

    @staticmethod
    def _load(path: Path) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(path.read_text("utf-8"))
            if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
                raise ValueError("Invalid object structure")
            return data
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise ValueError(f"{path} 파일이 손상됐어요. 원본을 보존했으니 복구 후 다시 시작해 주세요.") from exc

    @staticmethod
    def _write(path: Path, data: dict, *, backup: bool = True) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        if backup and path.name != "quotes.json" and path.exists():
            backup = path.with_suffix(".bak.tmp")
            backup.write_bytes(path.read_bytes())
            backup.replace(path.with_suffix(".bak"))
        tmp.replace(path)

    async def get(self, guild_id: int) -> dict[str, Any]:
        return dict(self._data.get(str(guild_id), {}))

    async def update(self, guild_id: int, **fields: Any) -> None:
        async with self._lock:
            key = str(guild_id)
            updated = {**self._data, key: {**self._data.get(key, {}), **fields}}
            self._write(self.path, updated)
            self._data = updated

    async def save_quote(self, quote: dict[str, Any]) -> None:
        async with self._lock:
            updated = {**self._quotes, str(quote["message_id"]): quote}
            self._write(self._quotes_path, updated)
            self._quotes = updated

    async def delete_quote(self, message_id: int) -> None:
        async with self._lock:
            if str(message_id) in self._quotes:
                updated = self._quotes.copy()
                del updated[str(message_id)]
                self._write(self._quotes_path, updated)
                self._quotes = updated

    async def monthly_quotes(self, guild_id: int, user_id: int, start: str, end: str) -> list[dict]:
        results = [dict(q) for q in self._quotes.values()
                   if q["guild_id"] == guild_id and q["author_id"] == user_id
                   and start <= q["created_at"] < end and q["reaction_count"] >= 2]
        return sorted(results, key=lambda q: -q["reaction_count"])[:100]

    async def get_quotes(self, guild_id: int, author_id: int, limit: int = 100) -> list[dict[str, Any]]:
        quotes = [
            dict(quote)
            for quote in self._quotes.values()
            if quote["guild_id"] == guild_id and quote["author_id"] == author_id and quote["reaction_count"] >= 2
        ]
        quotes.sort(key=lambda quote: (-quote["reaction_count"], quote["created_at"]))
        return quotes[:limit]


class MongoStorage(GuildStorage):
    def __init__(self, uri: str, db_name: str = "frenchtoast") -> None:
        super().__init__()
        from motor.motor_asyncio import AsyncIOMotorClient

        self._client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)
        self._col = self._client[db_name]["guilds"]
        self._quotes = self._client[db_name]["quotes"]
        self._records = self._client[db_name]["records"]

    async def record(self, key: str) -> dict:
        doc = await self._records.find_one({"_id": key})
        return doc["data"] if doc else {}

    async def _replace_record(self, key: str, data: dict) -> None:
        await self._records.replace_one({"_id": key}, {"_id": key, "data": data}, upsert=True)

    async def ensure_indexes(self) -> None:
        await self._quotes.create_index([
            ("guild_id", 1), ("author_id", 1), ("reaction_count", -1), ("created_at", 1),
        ])

    async def get(self, guild_id: int) -> dict[str, Any]:
        doc = await self._col.find_one({"_id": guild_id}) or {}
        doc.pop("_id", None)
        return doc

    async def update(self, guild_id: int, **fields: Any) -> None:
        await self._col.update_one({"_id": guild_id}, {"$set": fields}, upsert=True)

    async def save_quote(self, quote: dict[str, Any]) -> None:
        message_id = quote["message_id"]
        await self._quotes.update_one(
            {"_id": message_id},
            {"$set": {key: value for key, value in quote.items() if key != "message_id"}},
            upsert=True,
        )

    async def delete_quote(self, message_id: int) -> None:
        await self._quotes.delete_one({"_id": message_id})

    async def monthly_quotes(self, guild_id: int, user_id: int, start: str, end: str) -> list[dict]:
        cursor = self._quotes.find({
            "guild_id": guild_id, "author_id": user_id, "reaction_count": {"$gte": 2},
            "created_at": {"$gte": start, "$lt": end},
        }).sort("reaction_count", -1).limit(100)
        result = []
        async for doc in cursor:
            doc["message_id"] = doc.pop("_id")
            result.append(doc)
        return result

    async def get_quotes(self, guild_id: int, author_id: int, limit: int = 100) -> list[dict[str, Any]]:
        cursor = self._quotes.find({"guild_id": guild_id, "author_id": author_id, "reaction_count": {"$gte": 2}})
        cursor = cursor.sort([("reaction_count", -1), ("created_at", 1)]).limit(limit)
        quotes = []
        async for quote in cursor:
            quote["message_id"] = quote.pop("_id")
            quotes.append(quote)
        return quotes

    async def close(self) -> None:
        self._client.close()


def create_storage() -> GuildStorage:
    uri = os.getenv("MONGODB_URI")
    if uri:
        log.info("MongoDB 저장소 사용")
        return MongoStorage(uri, os.getenv("MONGODB_DATABASE") or "frenchtoast")
    log.warning("MONGODB_URI 미설정 → JSON 파일 저장소 사용 (Render에서는 재시작 시 초기화됨)")
    return JsonStorage()
