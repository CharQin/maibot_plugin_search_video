from pathlib import Path
from typing import ClassVar, Literal

from maibot_sdk import Field, PluginConfigBase


class PluginSection(PluginConfigBase):
    """插件启用状态与配置版本。"""

    __ui_label__ = "插件状态"
    __ui_icon__ = "power"
    __ui_order__ = 0

    enabled: bool = Field(
        default=True,
        description="是否启用搜索视频插件",
        json_schema_extra={"label": "启用插件"},
    )
    config_version: str = Field(
        default="1.0.0",
        description="插件配置结构版本，由插件自动维护",
        json_schema_extra={
            "label": "配置版本",
            "hidden": True,
            "hint": "用于配置迁移，请勿手动修改。",
        },
    )


class SearchSettings(PluginConfigBase):
    """搜索菜单、下载限制与消息提示设置。"""

    __ui_label__ = "搜索设置"
    __ui_icon__ = "search"
    __ui_order__ = 1

    bilibili_cookie: str = Field(
        default="",
        repr=False,
        description="用于访问 B 站的登录 Cookie，可选填",
        json_schema_extra={
            "label": "B站 Cookie",
            "placeholder": "留空时匿名访问 B 站",
            "hint": "填写已登录 B 站的 Cookie 可提高搜索和下载成功率。",
            "x-widget": "password",
        },
    )
    douyin_cookie: str = Field(
        default="",
        repr=False,
        description="用于搜索抖音的登录 Cookie，抖音搜索必填",
        json_schema_extra={
            "label": "抖音 Cookie",
            "placeholder": "请输入有效的抖音网页版 Cookie",
            "hint": "抖音搜索必须填写；仅保存在本插件配置中。",
            "x-widget": "password",
        },
    )
    video_count_per_page: int = Field(
        default=18,
        ge=2,
        le=20,
        description="搜索菜单每页最多显示的视频数量",
        json_schema_extra={"label": "每页视频数量"},
    )
    cards_per_row: int = Field(
        default=3,
        ge=2,
        le=5,
        description="视频菜单图片中每行排列的卡片数量",
        json_schema_extra={"label": "每行卡片数量"},
    )
    select_timeout: int = Field(
        default=60,
        ge=10,
        le=300,
        description="选片菜单保持可操作状态的时长，单位为秒",
        json_schema_extra={"label": "选片菜单有效期（秒）"},
    )
    download_timeout: int = Field(
        default=600,
        ge=10,
        le=900,
        description="下载并合并单个视频的最长等待时间，单位为秒",
        json_schema_extra={"label": "视频下载超时（秒）"},
    )
    max_duration: int = Field(
        default=600,
        ge=0,
        le=1800,
        description="允许下载发送的视频时长上限，单位为秒",
        json_schema_extra={
            "label": "视频时长上限（秒）",
            "hint": "超过上限时按下方处理方式执行；设为 0 表示所有视频都按超时长处理。",
        },
    )
    duration_limit_action: Literal["link", "text"] = Field(
        default="link",
        description="视频超过时长上限时发送的内容",
        json_schema_extra={
            "label": "超时长处理方式",
            "hint": "可发送原视频链接，或发送下方自定义的超时长提示文字。",
            "x-widget": "select",
            "options": [
                {"value": "link", "label": "发送原视频链接"},
                {"value": "text", "label": "发送超时长提示文字"},
            ],
        },
    )
    duration_limit_text: str = Field(
        default="该媒体时长超过限制",
        min_length=1,
        max_length=200,
        description="选择发送超时长提示文字时使用的内容",
        json_schema_extra={
            "label": "超时长提示文字",
            "placeholder": "该媒体时长超过限制",
            "hint": "仅在“超时长处理方式”选择“发送超时长提示文字”时发送。",
        },
    )
    max_video_mib: int = Field(
        default=50,
        ge=1,
        le=50,
        description="允许直接发送的视频文件大小上限，单位为 MiB",
        json_schema_extra={
            "label": "直接发送大小上限（MiB）",
            "hint": "超过上限时发送原视频链接，建议设置为 50 MiB；10–50 MiB 视频需在 MaiBot 中开启文件服务。",
        },
    )
    retry_times: int = Field(
        default=3,
        ge=0,
        le=5,
        description="搜索、下载封面或视频失败后的重试次数",
        json_schema_extra={"label": "失败重试次数"},
    )
    show_guidance_prompt: bool = Field(
        default=False,
        description="发送视频菜单后提示如何选择和翻页",
        json_schema_extra={"label": "显示选片操作提示"},
    )
    show_download_prompt: bool = Field(
        default=True,
        description="开始下载视频前发送视频标题提示",
        json_schema_extra={"label": "显示下载开始提示"},
    )
    is_save: bool = Field(
        default=False,
        description="将已下载的视频保存在插件数据目录中",
        json_schema_extra={
            "label": "保存已下载视频",
            "hint": "关闭时使用临时目录，视频发送完成后自动清理。",
        },
    )


class Settings(PluginConfigBase):
    """搜索视频插件的完整配置。"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    search: SearchSettings = Field(default_factory=SearchSettings)


class PluginConfig(SearchSettings):
    """运行时配置快照；写入路径由 MaiBot Host 授予。"""

    videos_dir: Path
    renderer_dir: Path
    font_path: ClassVar[Path] = Path(__file__).resolve().parents[1] / "hei.TTF"
    jpeg_quality: ClassVar[int] = 70

    @classmethod
    def for_host(cls, settings, paths):
        cfg = cls(
            **settings.model_dump(),
            videos_dir=(paths.data_dir if settings.is_save else paths.runtime_dir)
            / "videos",
            renderer_dir=paths.runtime_dir / "covers",
        )
        cfg.videos_dir.mkdir(parents=True, exist_ok=True)
        cfg.renderer_dir.mkdir(parents=True, exist_ok=True)
        return cfg
