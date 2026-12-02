from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
from abc import ABC, abstractmethod
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiohttp import ClientSession
from PIL import Image

from ..config import PluginConfig

VideoItem = dict[str, Any]


logger = logging.getLogger(__name__)


class BaseVideoSearcher(ABC):
    platform_key: str = ""
    platform_label: str = ""

    def __init__(self, config: PluginConfig) -> None:
        self.cfg = config

    async def close(self) -> None:
        return None

    @abstractmethod
    async def search_video(
        self, keyword: str, page: int = 1, count: int = 18
    ) -> list[VideoItem]:
        raise NotImplementedError

    @abstractmethod
    async def download_video(
        self,
        video_id: str,
        *,
        output_dir: Path,
        video_item: VideoItem | None = None,
    ) -> Path | None:
        raise NotImplementedError

    @abstractmethod
    def build_video_url(self, video_id: str) -> str:
        raise NotImplementedError

    def extract_video_id(self, video_item: VideoItem) -> str:
        return str(video_item.get("video_id") or "").strip()

    async def fetch_cover_image(self, url: str) -> Image.Image:
        normalized_url = self.normalize_cover_url(url)
        if not normalized_url:
            raise ValueError("empty cover url")

        cache_path = self._cover_cache_path(normalized_url)
        if cache_path.exists():
            try:
                with Image.open(cache_path) as cached:
                    return cached.convert("RGB")
            except OSError:
                pass  # 忽略损坏的旧缓存；校验并原子替换。

        async with self.get_cover_session().get(
            normalized_url,
            headers=self.build_cover_headers(normalized_url),
        ) as response:
            response.raise_for_status()
            data = await response.read()

        with Image.open(BytesIO(data)) as decoded:
            cover = decoded.convert("RGB")
        temp = cache_path.with_suffix("." + uuid4().hex + ".part")
        try:
            await asyncio.to_thread(temp.write_bytes, data)
            temp.replace(cache_path)
        finally:
            temp.unlink(missing_ok=True)
        return cover

    def normalize_cover_url(self, url: str) -> str:
        normalized_url = str(url or "").strip()
        if normalized_url.startswith("//"):
            return "https:" + normalized_url
        return normalized_url

    def build_cover_headers(self, url: str) -> dict[str, str]:
        del url
        return self._default_cover_headers()

    @staticmethod
    def _default_cover_headers() -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/137.0.0.0 Safari/537.36"
            ),
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }

    def get_cover_session(self) -> ClientSession:
        session = getattr(self, "session", None)
        if not isinstance(session, ClientSession):
            raise TypeError(
                f"{self.__class__.__name__} has no available client session"
            )
        return session

    @staticmethod
    def format_duration(seconds: int) -> str:
        seconds = max(0, int(seconds or 0))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours > 0:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes}:{secs:02d}"

    @staticmethod
    def safe_int(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def first_url(*candidates: Any) -> str:
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
            if isinstance(candidate, list):
                for item in candidate:
                    if isinstance(item, str) and item.strip():
                        return item.strip()
        return ""

    async def download_stream(
        self,
        session: ClientSession,
        url: str,
        save_path: Path,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        async with session.get(url, headers=headers) as response:
            response.raise_for_status()
            # 临时媒体文件按块直接写入，避免把大文件全部留在内存；这里不引入
            # 额外异步文件库，以保持插件在 MaiBot 共享环境中的零依赖安装。
            with save_path.open("wb") as file:
                async for chunk in response.content.iter_chunked(64 * 1024):
                    file.write(chunk)

    async def merge_file_to_mp4(
        self, video_file: Path, audio_file: Path, output_file: Path
    ) -> None:
        await self._run_ffmpeg(
            "-i",
            str(video_file),
            "-i",
            str(audio_file),
            "-c",
            "copy",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            str(output_file),
        )

    async def concat_files_to_mp4(
        self, input_files: list[Path], output_file: Path
    ) -> None:
        if len(input_files) == 1:
            shutil.copyfile(input_files[0], output_file)
            return

        concat_file = output_file.with_name(output_file.name + ".concat.txt")
        lines = ["ffconcat version 1.0"]
        for file in input_files:
            escaped = file.resolve().as_posix().replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            await self._run_ffmpeg(
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-c",
                "copy",
                str(output_file),
            )
        finally:
            concat_file.unlink(missing_ok=True)

    @staticmethod
    def _find_ffmpeg() -> str:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            return ffmpeg
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
        except ImportError as exc:
            raise FileNotFoundError(
                "未找到 FFmpeg，请确认 MaiBot 基础镜像包含 imageio-ffmpeg"
            ) from exc

        ffmpeg = get_ffmpeg_exe()
        if not ffmpeg:
            raise FileNotFoundError("imageio-ffmpeg 未提供可执行文件")
        return ffmpeg

    async def _run_ffmpeg(self, *args: str) -> None:
        process = await asyncio.create_subprocess_exec(
            self._find_ffmpeg(),
            "-nostdin",
            "-y",
            "-loglevel",
            "error",
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            if await process.wait():
                raise RuntimeError("FFmpeg 处理视频失败")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    def _cover_cache_path(self, url: str) -> Path:
        name = hashlib.md5(url.encode("utf-8")).hexdigest() + ".jpg"
        return self.cfg.renderer_dir / name
