from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import time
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
    cover_cache_max_files = 512
    cover_cache_max_age = 30 * 24 * 60 * 60
    cover_cache_prune_interval = 60 * 60
    max_cover_bytes = 8 * 1024 * 1024

    def __init__(self, config: PluginConfig) -> None:
        self.cfg = config
        self._last_cache_prune = 0.0
        self._cache_writes_since_prune = 0
        self._cache_prune_lock = asyncio.Lock()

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
        if not normalized_url.startswith(("http://", "https://")):
            raise ValueError("invalid cover url")

        cache_path = self._cover_cache_path(normalized_url)
        if cache_path.exists():
            try:
                with Image.open(cache_path) as cached:
                    cover = cached.convert("RGB")
                cache_path.touch()
                return cover
            except OSError:
                pass  # 忽略损坏的旧缓存；校验并原子替换。

        async with self.get_cover_session().get(
            normalized_url,
            headers=self.build_cover_headers(normalized_url),
        ) as response:
            response.raise_for_status()
            content_length = self.safe_int(response.headers.get("Content-Length"))
            if content_length > self.max_cover_bytes:
                raise ValueError("cover image is too large")
            data = await response.read()

        if not data or len(data) > self.max_cover_bytes:
            raise ValueError("cover image is empty or too large")
        with Image.open(BytesIO(data)) as decoded:
            cover = decoded.convert("RGB")
        temp = cache_path.with_suffix("." + uuid4().hex + ".part")
        try:
            await asyncio.to_thread(temp.write_bytes, data)
            temp.replace(cache_path)
        finally:
            temp.unlink(missing_ok=True)
        self._cache_writes_since_prune += 1
        await self._maybe_prune_cover_cache()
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
    def is_mp4_file(path: Path) -> bool:
        try:
            with path.open("rb") as file:
                header = file.read(12)
        except OSError:
            return False
        return len(header) >= 8 and header[4:8] == b"ftyp"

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
            await asyncio.to_thread(shutil.copyfile, input_files[0], output_file)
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
            stderr=asyncio.subprocess.PIPE,
        )
        stderr = b""
        try:
            _, stderr = await process.communicate()
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()

        if process.returncode:
            detail = stderr.decode("utf-8", "replace").strip()
            if len(detail) > 2000:
                detail = detail[-2000:]
            message = f"FFmpeg 处理视频失败（退出码 {process.returncode}）"
            if detail:
                message += f"：{detail}"
            logger.warning(message)
            raise RuntimeError(message)

    async def _maybe_prune_cover_cache(self) -> None:
        now = time.monotonic()
        if (
            self._cache_writes_since_prune < 64
            and now - self._last_cache_prune < self.cover_cache_prune_interval
        ):
            return
        async with self._cache_prune_lock:
            now = time.monotonic()
            if (
                self._cache_writes_since_prune < 64
                and now - self._last_cache_prune < self.cover_cache_prune_interval
            ):
                return
            self._cache_writes_since_prune = 0
            self._last_cache_prune = now
            await asyncio.to_thread(self._prune_cover_cache)

    def _prune_cover_cache(self, *, now: float | None = None) -> None:
        """限制封面缓存数量和部分文件寿命，避免长期运行占满磁盘。"""
        current = time.time() if now is None else now
        active: list[tuple[float, Path]] = []
        try:
            paths = list(self.cfg.renderer_dir.iterdir())
        except OSError:
            return

        for path in paths:
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue

            if path.suffix == ".part":
                if current - stat.st_mtime > 24 * 60 * 60:
                    path.unlink(missing_ok=True)
                continue
            if path.suffix.lower() not in {".jpg", ".jpeg"}:
                continue
            if current - stat.st_mtime > self.cover_cache_max_age:
                path.unlink(missing_ok=True)
                continue
            active.append((stat.st_mtime, path))

        overflow = len(active) - self.cover_cache_max_files
        if overflow <= 0:
            return
        for _, path in sorted(active)[:overflow]:
            path.unlink(missing_ok=True)

    def _cover_cache_path(self, url: str) -> Path:
        name = hashlib.md5(url.encode("utf-8")).hexdigest() + ".jpg"
        return self.cfg.renderer_dir / name
