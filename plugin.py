"""MaiBot SDK 2 视频搜索插件入口。

本插件基于饰乐（Zhalstar）的 AstrBot 原作
https://github.com/Zhalstar/astrbot_plugin_search_video 适配而来。
"""

import asyncio
import logging
import re
from dataclasses import dataclass, field

from maibot_sdk import Command, HookHandler, MaiBotPlugin, Tool
from maibot_sdk.types import HookMode, ToolParameterInfo, ToolParamType

from .core.config import PluginConfig, Settings
from .core.video_service import VideoService

logger = logging.getLogger(__name__)
SEARCH = r"^/?(?P<site>[Bb]站搜索|搜视频|抖音搜索)(?:\s+(?P<keyword>.+))?$"
PAGE = re.compile(r"(?:页\s*([0-9]{1,4})|([0-9]{1,4})\s*页)")


@dataclass
class Menu:
    site: str
    keyword: str
    videos: list = field(default_factory=list)
    loader: asyncio.Task | None = None
    expiry: asyncio.TimerHandle | None = None


class SearchVideoPlugin(MaiBotPlugin):
    config_model = Settings

    def __init__(self):
        super().__init__()
        self.menus: dict[tuple[str, str], Menu] = {}
        self.tasks: set[asyncio.Task] = set()
        self.service: VideoService | None = None

    async def on_load(self):
        if self.config.plugin.enabled:
            self.service = VideoService(
                PluginConfig.for_host(self.config.search, self.ctx.paths), self.ctx
            )

    async def on_unload(self):
        for key in list(self.menus):
            self._forget(key)
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.service:
            await self.service.close()
            self.service = None

    async def on_config_update(self, scope, config_data, version):
        # Runner 已经更新 self.config；丢弃包含旧 Cookie 的 HTTP 会话。
        if scope == "self":
            await self.on_unload()
            await self.on_load()

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and (exc := t.exception()):
                logger.error("搜索视频后台任务失败", exc_info=exc)

        task.add_done_callback(done)
        return task

    def _forget(self, key):
        menu = self.menus.pop(key, None)
        if menu:
            if menu.expiry:
                menu.expiry.cancel()
            if menu.loader and menu.loader is not asyncio.current_task():
                menu.loader.cancel()

    def _load_page(self, key, menu, page):
        if menu.expiry:
            menu.expiry.cancel()
        menu.loader = self._spawn(self._display(key, menu, page))

    async def _display(self, key, menu, page):
        stream = key[0]
        try:
            videos = await self.service.search(menu.site, menu.keyword, page)
            if not videos:
                text = (
                    "没有更多结果，仍可选择上一张菜单中的视频。"
                    if menu.videos
                    else "没有搜到视频，请换个关键词或检查 Cookie。"
                )
                await self.ctx.send.text(text, stream)
            elif await self.service.show_menu(stream, menu.site, videos):
                menu.videos = videos
                if self.config.search.show_guidance_prompt:
                    await self.ctx.send.text(
                        f"请在 {self.config.search.select_timeout} 秒内回复序号，或发「页2」翻页。",
                        stream,
                    )
        except Exception:
            logger.warning("搜索或发送菜单失败", exc_info=True)
            await self.ctx.send.text("搜索失败，请稍后再试。", stream)
        finally:
            if self.menus.get(key) is menu:
                menu.loader = None
                if menu.videos:
                    menu.expiry = asyncio.get_running_loop().call_later(
                        self.config.search.select_timeout, self._forget, key
                    )
                else:
                    self._forget(key)

    @Command("search_video", description="按关键字搜索视频并展示菜单", pattern=SEARCH)
    async def search_command(
        self, stream_id="", user_id="", matched_groups=None, **kwargs
    ):
        if not self.service or not stream_id or not user_id:
            return False, None, False
        groups = matched_groups or {}
        site = "douyin" if groups.get("site") == "抖音搜索" else "bilibili"
        keyword = (groups.get("keyword") or "").strip()
        if not keyword:
            await self.ctx.send.text(
                "请提供关键词，例如「B站搜索 大熊猫」或「抖音搜索 大熊猫」。", stream_id
            )
        elif site == "douyin" and not self.config.search.douyin_cookie.strip():
            await self.ctx.send.text(
                "抖音搜索需要 Cookie，请管理员在插件配置中填写「抖音 Cookie」。",
                stream_id,
            )
        else:
            key = (stream_id, user_id)
            self._forget(key)
            menu = self.menus[key] = Menu(site, keyword)
            self._load_page(key, menu, 1)
        return True, None, True

    @HookHandler(
        "chat.receive.after_process",
        name="search_video_selection",
        mode=HookMode.BLOCKING,
        description="仅在本人当前搜索菜单中处理序号和页码",
    )
    async def selection(self, message=None, **kwargs):
        if not self.menus or not isinstance(message, dict) or message.get("is_notify"):
            return {"action": "continue"}
        message_info = message.get("message_info")
        if not isinstance(message_info, dict):
            return {"action": "continue"}
        user_info = message_info.get("user_info")
        if not isinstance(user_info, dict):
            return {"action": "continue"}
        key = (message.get("session_id"), user_info.get("user_id"))
        menu = self.menus.get(key)
        if not menu or not menu.videos:
            return {"action": "continue"}
        text = (message.get("processed_plain_text") or "").strip()
        page = PAGE.fullmatch(text)
        number = re.fullmatch(r"[0-9]{1,4}", text)
        if not (page or number):
            # 普通聊天原样交还麦麦，不重放消息，也不拦截其他插件的命令。
            self._forget(key)
            return {"action": "continue"}
        if menu.loader:
            self._spawn(self.ctx.send.text("菜单正在更新，请稍候。", key[0]))
        elif page:
            target = int(page[1] or page[2])
            if target:
                self._load_page(key, menu, target)
            else:
                self._spawn(self.ctx.send.text("页码从 1 开始。", key[0]))
        elif 1 <= int(text) <= len(menu.videos):
            self._forget(key)
            self._spawn(self.service.deliver(key[0], menu.videos[int(text) - 1]))
        else:
            self._spawn(
                self.ctx.send.text(
                    f"请输入 1 到 {len(menu.videos)} 之间的序号。", key[0]
                )
            )
        return {"action": "abort"}

    @Tool(
        "llm_search_and_send_video",
        description="用户希望看视频时，搜索 B 站、挑选最匹配的一项并发到当前聊天。",
        parameters=[
            ToolParameterInfo(
                name="keyword",
                param_type=ToolParamType.STRING,
                description="搜索关键词",
                required=True,
            ),
            ToolParameterInfo(
                name="limit",
                param_type=ToolParamType.INTEGER,
                description="候选数上限，默认 20",
                required=False,
                default=20,
            ),
        ],
    )
    async def llm_search(self, stream_id="", keyword="", limit=20, **kwargs):
        if not self.service or not stream_id or not str(keyword or "").strip():
            return {"success": False, "content": "没有有效聊天或搜索词，未发送。"}
        try:
            limit = max(1, min(20, int(limit)))
        except (ValueError, TypeError):
            limit = 20
        self._spawn(self._auto_send(stream_id, keyword.strip(), limit))
        return {
            "success": True,
            "content": "已开始搜索，插件会在当前聊天发送结果，请不要重复调用。",
        }

    async def _auto_send(self, stream, keyword, limit):
        try:
            videos = await self.service.search("bilibili", keyword, 1)
            if videos:
                selected = await self.service.choose(keyword, videos, limit)
                await self.service.deliver(stream, selected)
            else:
                await self.ctx.send.text("没有搜到相关视频。", stream)
        except Exception:
            logger.warning("自动搜视频失败", exc_info=True)
            await self.ctx.send.text("自动搜视频失败，请稍后再试。", stream)


def create_plugin():
    return SearchVideoPlugin()
