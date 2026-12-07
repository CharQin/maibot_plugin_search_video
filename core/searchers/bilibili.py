from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout

from ..config import PluginConfig
from .base import BaseVideoSearcher, VideoItem

logger = logging.getLogger(__name__)


class BilibiliSearcher(BaseVideoSearcher):
    platform_key = "bilibili"
    platform_label = "B站"

    def __init__(self, config: PluginConfig) -> None:
        super().__init__(config)
        self.search_api = "https://api.bilibili.com/x/web-interface/search/type"
        self.view_api = "https://api.bilibili.com/x/web-interface/view"
        self.playurl_api = "https://api.bilibili.com/x/player/playurl"
        self.home_url = "https://www.bilibili.com"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/137.0.0.0 Safari/537.36"
            ),
            "Referer": "https://search.bilibili.com",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if self.cfg.bilibili_cookie.strip():
            self.headers["Cookie"] = self.cfg.bilibili_cookie.strip()
        self.session = ClientSession(
            timeout=ClientTimeout(total=self.cfg.download_timeout),
        )
        self._search_ready = False

    async def close(self) -> None:
        await self.session.close()

    async def search_video(
        self,
        keyword: str,
        page: int = 1,
        count: int = 18,
    ) -> list[VideoItem]:
        params = {
            "search_type": "video",
            "keyword": keyword,
            "page": page,
            "page_size": count,
        }
        retries = 1 + self.cfg.retry_times

        for attempt in range(1, retries + 1):
            try:
                await self._prepare_search_session(keyword)
                async with self.session.get(
                    self.search_api,
                    params=params,
                    headers=self._build_search_headers(keyword),
                ) as response:
                    response.raise_for_status()
                    text = await response.text()
                    data = self._parse_search_response(
                        text,
                        response.headers.get("content-type"),
                    )
            except (ClientError, TimeoutError, ValueError) as exc:
                self._search_ready = False
                logger.warning(
                    "bilibili search failed (%s/%s): %s",
                    attempt,
                    retries,
                    exc,
                )
                continue

            if data.get("code") == 0:
                payload = data.get("data")
                search_data = payload if isinstance(payload, dict) else {}
                result = search_data.get("result")
                rows = result[:count] if isinstance(result, list) else []
                normalized: list[VideoItem] = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    item = self._normalize_search_item(row)
                    if item is not None:
                        normalized.append(item)
                return normalized

            logger.warning(
                "bilibili search returned code=%s message=%s",
                data.get("code"),
                data.get("message"),
            )

            if attempt < retries:
                await asyncio.sleep(attempt)

        return []

    async def download_video(
        self,
        video_id: str,
        *,
        output_dir: Path,
        video_item: VideoItem | None = None,
    ) -> Path | None:
        del video_item
        video_headers = self._build_video_headers(video_id)

        view_info = await self._request_api(
            self.view_api,
            {"bvid": video_id},
            headers=video_headers,
        )
        pages = view_info.get("pages")
        first_page = (
            next((page for page in pages if isinstance(page, dict)), {})
            if isinstance(pages, list)
            else {}
        )
        cid = self.safe_int(view_info.get("cid") or first_page.get("cid"))
        if not cid:
            raise ValueError(f"B站视频缺少 cid：{video_id}")

        play_info = await self._request_api(
            self.playurl_api,
            {
                "bvid": video_id,
                "cid": cid,
                "qn": 64,
                "fnval": 4048,
                "fnver": 0,
                "fourk": 1,
            },
            headers=video_headers,
        )

        if isinstance(play_info.get("dash"), dict):
            return await self._download_dash(video_id, play_info["dash"], output_dir)
        if isinstance(play_info.get("durl"), list):
            return await self._download_durl(video_id, play_info["durl"], output_dir)
        raise ValueError(f"B站播放接口未返回可用视频流：{video_id}")

    def build_video_url(self, video_id: str) -> str:
        return f"https://www.bilibili.com/video/{video_id}"

    async def _request_api(
        self,
        url: str,
        params: dict[str, Any],
        *,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        async with self.session.get(url, params=params, headers=headers) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
        if not isinstance(payload, dict):
            raise TypeError("B站接口返回内容不是 JSON 对象")
        if payload.get("code") != 0:
            raise RuntimeError(
                f"B站接口错误 code={payload.get('code')} "
                f"message={payload.get('message')}"
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise TypeError("B站接口缺少 data 对象")
        return data

    async def _download_dash(
        self,
        video_id: str,
        dash: dict[str, Any],
        output_dir: Path,
    ) -> Path:
        video_stream = self._select_video_stream(dash.get("video"))
        audio_stream = self._select_audio_stream(dash.get("audio"))
        if not video_stream:
            raise ValueError(f"B站视频流不可用：{video_id}")
        if not audio_stream:
            raise ValueError(f"B站音频流不可用：{video_id}")

        video_urls = self._stream_urls(video_stream)
        audio_urls = self._stream_urls(audio_stream)
        if not video_urls or not audio_urls:
            raise ValueError(f"B站音视频流缺少下载地址：{video_id}")

        video_file = output_dir / f"bilibili-{video_id}-video.m4s"
        audio_file = output_dir / f"bilibili-{video_id}-audio.m4s"
        output_file = output_dir / f"bilibili-{video_id}.mp4"
        media_headers = self._build_media_headers(video_id)

        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(
                    self._download_first_available(
                        video_urls, video_file, media_headers
                    )
                )
                group.create_task(
                    self._download_first_available(
                        audio_urls, audio_file, media_headers
                    )
                )
            await self.merge_file_to_mp4(video_file, audio_file, output_file)
            self._require_output(output_file)
            return output_file
        except Exception:
            output_file.unlink(missing_ok=True)
            raise
        finally:
            video_file.unlink(missing_ok=True)
            audio_file.unlink(missing_ok=True)

    async def _download_durl(
        self,
        video_id: str,
        durl: list[dict[str, Any]],
        output_dir: Path,
    ) -> Path:
        parts: list[list[str]] = []
        for item in durl:
            if not isinstance(item, dict):
                continue
            urls = self._stream_urls(item)
            if urls:
                parts.append(urls)
        if not parts:
            raise ValueError(f"B站渐进式视频流缺少下载地址：{video_id}")

        output_file = output_dir / f"bilibili-{video_id}.mp4"
        part_files = [
            output_dir / f"bilibili-{video_id}-part-{index}.m4s"
            for index in range(1, len(parts) + 1)
        ]
        media_headers = self._build_media_headers(video_id)

        try:
            for urls, part_file in zip(parts, part_files, strict=True):
                await self._download_first_available(urls, part_file, media_headers)
            await self.concat_files_to_mp4(part_files, output_file)
            self._require_output(output_file)
            return output_file
        except Exception:
            output_file.unlink(missing_ok=True)
            raise
        finally:
            for part_file in part_files:
                part_file.unlink(missing_ok=True)

    async def _download_first_available(
        self,
        urls: list[str],
        save_path: Path,
        headers: dict[str, str],
    ) -> None:
        last_error: Exception | None = None
        for url in urls:
            try:
                await self.download_stream(
                    self.session,
                    url,
                    save_path,
                    headers=headers,
                )
                if save_path.is_file() and save_path.stat().st_size:
                    return
                last_error = OSError("视频 CDN 返回空文件")
            except Exception as exc:  # noqa: BLE001 - 备用 CDN 都应尝试
                last_error = exc
                logger.debug("B站媒体 CDN 下载失败：%s", type(exc).__name__)
            save_path.unlink(missing_ok=True)
        raise RuntimeError("B站媒体 CDN 全部不可用") from last_error

    @staticmethod
    def _require_output(output_file: Path) -> None:
        if not output_file.is_file() or not output_file.stat().st_size:
            raise OSError("FFmpeg 未生成有效的视频文件")

    @classmethod
    def _select_video_stream(cls, streams: Any) -> dict[str, Any] | None:
        if not isinstance(streams, list):
            return None
        candidates = [stream for stream in streams if isinstance(stream, dict)]
        if not candidates:
            return None

        # QQ/OneBot 对 AVC 的兼容性最好；仅在完全没有 AVC 时回退到其他编码。
        avc = [stream for stream in candidates if cls._is_avc_stream(stream)]
        preferred_avc = [
            stream for stream in avc if cls.safe_int(stream.get("quality")) <= 64
        ]
        if preferred_avc:
            selected = preferred_avc
        elif avc:
            selected = avc
        else:
            preferred = [
                stream
                for stream in candidates
                if cls.safe_int(stream.get("quality")) <= 64
            ]
            selected = preferred or candidates
        return max(
            selected,
            key=lambda stream: (
                cls.safe_int(stream.get("quality")),
                cls.safe_int(stream.get("bandwidth")),
                cls.safe_int(stream.get("id")),
            ),
        )

    @classmethod
    def _select_audio_stream(cls, streams: Any) -> dict[str, Any] | None:
        if not isinstance(streams, list):
            return None
        candidates = [stream for stream in streams if isinstance(stream, dict)]
        if not candidates:
            return None
        ranks = {30216: 1, 30232: 2, 30280: 3}
        ranked = [stream for stream in candidates if stream.get("id") in ranks]
        if ranked:
            return max(
                ranked,
                key=lambda stream: (
                    ranks.get(cls.safe_int(stream.get("id")), 0),
                    cls.safe_int(stream.get("bandwidth")),
                ),
            )
        mp4a = [
            stream
            for stream in candidates
            if str(stream.get("codecs") or "").lower().startswith("mp4a")
        ]
        return (mp4a or candidates)[0]

    @classmethod
    def _is_avc_stream(cls, stream: dict[str, Any]) -> bool:
        return cls.safe_int(stream.get("codecid")) == 7 or str(
            stream.get("codecs") or ""
        ).lower().startswith("avc")

    @staticmethod
    def _stream_urls(stream: dict[str, Any]) -> list[str]:
        urls: list[str] = []
        for key in ("baseUrl", "base_url", "url", "backupUrl", "backup_url"):
            value = stream.get(key)
            candidates = value if isinstance(value, (list, tuple)) else [value]
            for candidate in candidates:
                if isinstance(candidate, str) and candidate.strip():
                    url = candidate.strip()
                    if url not in urls:
                        urls.append(url)
        return urls

    def _build_video_headers(self, video_id: str) -> dict[str, str]:
        headers = dict(self.headers)
        headers["Referer"] = self.build_video_url(video_id)
        return headers

    def _build_media_headers(self, video_id: str) -> dict[str, str]:
        # Cookie 只发给 B站 API，不跟随重定向或下载链接泄露给第三方 CDN。
        return {
            "User-Agent": self.headers["User-Agent"],
            "Referer": self.build_video_url(video_id),
            "Accept": "*/*",
        }

    async def _prepare_search_session(self, keyword: str) -> None:
        if self._search_ready:
            return

        async with self.session.get(
            self.home_url,
            headers=self._build_home_headers(keyword),
        ) as response:
            response.raise_for_status()
            await response.read()
        self._search_ready = True

    def _build_home_headers(self, keyword: str) -> dict[str, str]:
        headers = dict(self.headers)
        headers["Referer"] = f"https://search.bilibili.com/all?keyword={quote(keyword)}"
        return headers

    def _build_search_headers(self, keyword: str) -> dict[str, str]:
        headers = dict(self.headers)
        headers["Referer"] = f"https://search.bilibili.com/all?keyword={quote(keyword)}"
        return headers

    def build_cover_headers(self, url: str) -> dict[str, str]:
        del url
        headers = self._default_cover_headers()
        headers["Referer"] = "https://www.bilibili.com/"
        return headers

    @staticmethod
    def _parse_search_response(
        text: str,
        content_type: str | None,
    ) -> dict[str, Any]:
        if (
            content_type and "json" in content_type.lower()
        ) or text.lstrip().startswith("{"):
            payload = json.loads(text)
            if not isinstance(payload, dict):
                raise ValueError("B站搜索接口返回内容不是 JSON 对象")
            return payload
        preview = " ".join(text.strip().split())[:160]
        raise ValueError(
            "unexpected bilibili search response content type: "
            f"{content_type or 'unknown'}; preview={preview}"
        )

    def _normalize_search_item(self, raw: dict[str, Any]) -> VideoItem | None:
        video_id = str(raw.get("bvid") or "").strip()
        if not re.fullmatch(r"BV[A-Za-z0-9]{10}", video_id):
            return None

        cover = str(raw.get("pic") or "").strip()
        if cover.startswith("//"):
            cover = "https:" + cover

        return {
            "platform": self.platform_key,
            "platform_label": self.platform_label,
            "video_id": video_id,
            "title": str(raw.get("title") or ""),
            "author": str(raw.get("author") or ""),
            "duration": str(raw.get("duration") or "0:00"),
            "play": self.safe_int(raw.get("play")),
            "tags": str(raw.get("tag") or ""),
            "cover": cover,
            "url": str(raw.get("arcurl") or self.build_video_url(video_id)),
            "raw": raw,
        }
