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


class DouyinSearcher(BaseVideoSearcher):
    platform_key = "douyin"
    platform_label = "抖音"

    def __init__(self, config: PluginConfig) -> None:
        super().__init__(config)
        self.search_api = "https://www.douyin.com/aweme/v1/web/search/item/"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/137.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.douyin.com/search/python?source=switch_tab&type=video",
            "Origin": "https://www.douyin.com",
            "Accept": "application/json, text/plain, */*",
            "Cookie": self.cfg.douyin_cookie,
        }
        self.session = ClientSession(
            timeout=ClientTimeout(total=self.cfg.download_timeout),
        )

    async def close(self) -> None:
        await self.session.close()

    async def search_video(
        self,
        keyword: str,
        page: int = 1,
        count: int = 18,
    ) -> list[VideoItem]:
        if not self.cfg.douyin_cookie.strip():
            logger.warning("douyin cookie is empty, skip douyin search")
            return []

        params = {
            "device_platform": "webapp",
            "aid": "6383",
            "channel": "channel_pc_web",
            "search_channel": "aweme_video_web",
            "pc_client_type": "1",
            "version_code": "170400",
            "version_name": "17.4.0",
            "cookie_enabled": "true",
            "keyword": keyword,
            "offset": str(max(page - 1, 0) * count),
            "count": count,
            "sort_type": "0",
        }
        webid = self._extract_webid(self.cfg.douyin_cookie)
        if webid:
            params["webid"] = webid

        retries = 1 + self.cfg.retry_times
        for attempt in range(1, retries + 1):
            try:
                async with self.session.get(
                    self.search_api,
                    params=params,
                    headers=self._build_search_headers(keyword),
                ) as response:
                    response.raise_for_status()
                    data = await response.json()

                if not isinstance(data, dict):
                    raise TypeError("抖音搜索接口返回内容不是 JSON 对象")
                if str(data.get("status_code")) == "0":
                    rows = data.get("data")
                    if not isinstance(rows, list):
                        rows = data.get("aweme_list")
                    if not isinstance(rows, list):
                        rows = []
                    normalized: list[VideoItem] = []
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        item = self._normalize_search_row(row)
                        if item is not None:
                            normalized.append(item)
                    return normalized[:count]

                logger.warning(
                    "douyin search returned status_code=%s status_msg=%s",
                    data.get("status_code"),
                    data.get("status_msg"),
                )
            except (ClientError, TimeoutError, ValueError, OSError) as exc:
                logger.warning(
                    "douyin search failed (%s/%s): %s",
                    attempt,
                    retries,
                    exc,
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
        aweme = self._extract_aweme(video_item) if video_item else None
        if aweme is None:
            aweme = await self._fetch_aweme_from_detail_page(video_id)
        if aweme is None:
            return None

        video_urls = self._extract_video_urls(aweme)
        if not video_urls:
            logger.error("failed to extract douyin video url: %s", video_id)
            return None

        output_file = output_dir / f"douyin-{video_id}.mp4"
        last_error: Exception | None = None
        for video_url in video_urls:
            try:
                await self.download_stream(
                    self.session,
                    video_url,
                    output_file,
                    headers=self.build_cover_headers(video_url),
                )
                if (
                    output_file.is_file()
                    and output_file.stat().st_size
                    and self.is_mp4_file(output_file)
                ):
                    return output_file
                raise OSError("抖音 CDN 未返回有效 MP4")
            except (ClientError, TimeoutError, ValueError, OSError) as exc:
                last_error = exc
                output_file.unlink(missing_ok=True)
                logger.debug(
                    "douyin CDN attempt failed (%s): %s",
                    video_id,
                    type(exc).__name__,
                )

        logger.error(
            "douyin download failed after %s CDN attempt(s): %s",
            len(video_urls),
            last_error,
        )
        return None

    def build_video_url(self, video_id: str) -> str:
        return f"https://www.douyin.com/video/{video_id}"

    def build_cover_headers(self, url: str) -> dict[str, str]:
        del url
        headers = self._default_cover_headers()
        headers["Referer"] = "https://www.douyin.com/"
        return headers

    def _build_search_headers(self, keyword: str) -> dict[str, str]:
        headers = dict(self.headers)
        headers["Referer"] = (
            f"https://www.douyin.com/search/{quote(keyword)}?source=switch_tab&type=video"
        )
        return headers

    @staticmethod
    def _extract_webid(cookie: str) -> str:
        matched = re.search(r"(?:^|;\s*)s_v_web_id=verify_([^;]+)", cookie)
        if matched:
            return matched.group(1).strip()
        return ""

    def _normalize_search_row(self, row: dict[str, Any]) -> VideoItem | None:
        if not isinstance(row, dict):
            return None
        aweme = row.get("aweme_info")
        if not isinstance(aweme, dict) or not re.fullmatch(
            r"[0-9]{1,20}", str(aweme.get("aweme_id", ""))
        ):
            return None
        item = self._normalize_aweme(aweme)
        item["raw"] = row
        return item

    @staticmethod
    def _as_dict(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def _normalize_aweme(self, aweme: dict[str, Any]) -> VideoItem:
        author = self._as_dict(aweme.get("author"))
        video_data = self._as_dict(aweme.get("video"))
        stats = self._as_dict(aweme.get("statistics"))
        video_id = str(aweme.get("aweme_id") or "").strip()
        cover_data = self._as_dict(video_data.get("cover"))
        origin_cover = self._as_dict(video_data.get("origin_cover"))
        dynamic_cover = self._as_dict(video_data.get("dynamic_cover"))
        cover = self.first_url(
            cover_data.get("url_list"),
            origin_cover.get("url_list"),
            dynamic_cover.get("url_list"),
        )
        duration_ms = self.safe_int(video_data.get("duration"))

        return {
            "platform": self.platform_key,
            "platform_label": self.platform_label,
            "video_id": video_id,
            "title": str(aweme.get("desc") or ""),
            "author": str(author.get("nickname") or ""),
            "duration": self.format_duration(duration_ms // 1000),
            "play": self.safe_int(stats.get("play_count") or stats.get("digg_count")),
            "tags": "",
            "cover": cover,
            "url": self.build_video_url(video_id),
            "raw": aweme,
        }

    def _extract_aweme(self, video_item: VideoItem | None) -> dict[str, Any] | None:
        if not video_item:
            return None
        raw = video_item.get("raw")
        if isinstance(raw, dict):
            aweme = raw.get("aweme_info")
            if isinstance(aweme, dict):
                return aweme
            if "video" in raw or "author" in raw:
                return raw
        return None

    def _extract_video_urls(self, aweme: dict[str, Any]) -> list[str]:
        video_data = self._as_dict(aweme.get("video"))
        candidates: list[str] = []

        def add_address(value: Any) -> None:
            address = self._as_dict(value)
            urls = address.get("url_list")
            if not isinstance(urls, list):
                return
            for raw_url in urls:
                url = str(raw_url or "").strip()
                if not url or not url.startswith(("http://", "https://")):
                    continue
                if "playwm" in url:
                    url = url.replace("playwm", "play")
                if url not in candidates:
                    candidates.append(url)

        # 先使用无水印播放地址；download_addr 仅作为最后的 CDN 回退。
        add_address(video_data.get("play_addr_h264"))
        add_address(video_data.get("play_addr"))

        bit_rates = video_data.get("bit_rate")
        if isinstance(bit_rates, list):
            ranked = sorted(
                (item for item in bit_rates if isinstance(item, dict)),
                key=lambda item: (
                    self.safe_int(item.get("data_size")),
                    self.safe_int(item.get("bit_rate")),
                ),
                reverse=True,
            )
            for bit_rate in ranked:
                add_address(bit_rate.get("play_addr"))

        add_address(video_data.get("download_addr"))
        return candidates

    async def _fetch_aweme_from_detail_page(
        self,
        video_id: str,
    ) -> dict[str, Any] | None:
        detail_url = self.build_video_url(video_id)
        try:
            async with self.session.get(detail_url, headers=self.headers) as response:
                response.raise_for_status()
                html = await response.text()
        except (ClientError, TimeoutError, ValueError, OSError) as exc:
            logger.error("failed to request douyin detail page %s: %s", video_id, exc)
            return None

        matched = re.search(
            r"window\._ROUTER_DATA\s*=\s*(.*?)</script>",
            html,
            re.DOTALL,
        )
        if not matched:
            logger.error("failed to extract douyin router data: %s", video_id)
            return None

        try:
            router_data = json.loads(matched.group(1).strip())
        except json.JSONDecodeError as exc:
            logger.error("failed to decode douyin router data %s: %s", video_id, exc)
            return None

        if not isinstance(router_data, dict):
            return None
        loader_data = router_data.get("loaderData")
        if not isinstance(loader_data, dict):
            return None
        for page_data in loader_data.values():
            if not isinstance(page_data, dict):
                continue
            video_info = self._as_dict(page_data.get("videoInfoRes"))
            item_list = video_info.get("item_list")
            if (
                isinstance(item_list, list)
                and item_list
                and isinstance(item_list[0], dict)
            ):
                return item_list[0]
        return None
