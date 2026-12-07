# 搜索视频 · MaiBot 版

> **原作声明**  
> 本插件是由饰乐（Zhalstar）创作的 AstrBot 插件 [`astrbot_plugin_search_video`](https://github.com/Zhalstar/astrbot_plugin_search_video) 适配而来的 MaiBot 版本。  
> 原作者：饰乐（Zhalstar）  
> 原作版本：v1.4.2  
> 原作许可证：AGPL-3.0  
> 本仓库是社区适配版本，不代表原作者发布了该 MaiBot 版本。

在聊天中搜索 B 站、抖音视频，把封面菜单发到当前聊天，由搜索者翻页和点播；也提供由麦麦自动选片的工具。此目录是独立的 MaiBot 插件，不需要安装 AstrBot。插件类别为“媒体”。

当前版本：**v1.0.5**。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 安装

1. 使用 **MaiBot 1.4.9（SDK 2.23.0，Python 3.12+）**。本版使用 SDK 2，不能直接安装到使用旧版 `BasePlugin` 插件系统的麦麦。
2. 将整个 `search_video_plugin` 文件夹放到**目标麦麦实例**的 `plugins` 目录。如果拿到的是 ZIP，直接解压到 `plugins`；确认目录只有一层：`plugins/search_video_plugin/_manifest.json` 与 `plugin.py` 同级。不要复制外层工作目录或 AstrBot 原版。
3. **无需额外安装 Python 依赖。** 本插件只使用 MaiBot 1.4.9 基础镜像已有的 `aiohttp`、`Pillow` 和 `imageio-ffmpeg`，清单中的 `dependencies` 为空，因此不会触发宿主全局 pip 安装，也不会被其他插件的依赖版本冲突连带阻塞。`requirements.txt` 仅作说明，不需要执行。B 站音视频合并会先使用系统 `ffmpeg`，找不到时使用 `imageio-ffmpeg`；两者均由基础镜像提供。
4. 重启麦麦（或重新加载插件）。在 WebUI 插件管理中确认 **搜索视频** 已启用，插件 ID 为 `local.search-video`。没有 WebUI 时可编辑首次加载生成的 `plugins/search_video_plugin/config.toml`，保留 `[plugin]` 配置节及其 `config_version`。
5. **如需发送 10～50 MiB 视频，必须开启 MaiBot 文件服务。** 在 `config/bot_config.toml` 中将 `[capabilities]` 下的 `files` 设为 `true`，并在 `host/config.toml` 设置适配器可访问的 `public_base_url`。同机 Docker 网络可设为 `http://maibot:8001`；公网部署应使用实际的 HTTPS 地址。未开启时插件会发送明确提示并降级为原视频链接。

## 第一次使用

| 发到聊天里的内容 | 作用 |
| --- | --- |
| `B站搜索 大熊猫` | 显示 B 站搜索菜单；`b站搜索`、`搜视频` 是别名，也支持前缀 `/` |
| `抖音搜索 海边日落` | 显示抖音搜索菜单，需先在配置中填写抖音 Cookie |
| `页2` 或 `2页` | 跳到第 2 页；没有更多结果时，上一页仍可选 |
| `1` | 选择当前菜单的第 1 个视频 |

菜单默认有效 **60 秒**，按聊天和发起人分别保存。其他群友发数字不会替你选择；你发普通聊天或超时后，麦麦不会继续把数字当作选片。想让麦麦直接选片，可以自然地说「帮我找个大熊猫的视频发来」；是否调用 `llm_search_and_send_video` 由麦麦决定。自动选片使用 B 站；选择模型不可用时用首条候选。

## 配置与投递

所有业务选项在 `[search]` 中（WebUI 可直接编辑），配置页已按中文标题和中文说明展示。

| 选项 | 默认 | 说明 |
| --- | --- | --- |
| B站 Cookie / 抖音 Cookie | 空 | B 站可选，抖音搜索必填。仅在本机配置中填写；不要发到聊天或打进安装包 |
| 每页视频数量 / 每行卡片数量 | 18 / 3 | 每页候选上限 / 每行卡片数 |
| 选片菜单有效期 / 视频下载超时 | 60 / 600 秒 | 选片有效期 / 单个视频下载及合并总时限 |
| 视频时长上限 / 超时长处理方式 | 600 秒 / 原视频链接 | 超过上限时可选择发送原视频链接或自定义提示文字；设为 `0` 表示所有视频都按超时长处理 |
| 超时长提示文字 | 该媒体时长超过限制 | 选择“发送超时长提示文字”时发送，可在 WebUI 中自定义 |
| 直接发送大小上限 | 50 MiB | 限制直接发送的文件大小；可在 1～50 MiB 之间调整，建议 50 MiB。10～50 MiB 需要开启 MaiBot 文件服务 |
| 显示选片操作提示 / 显示下载开始提示 | 关 / 开 | 菜单后的操作提示 / 开始下载时的提示 |
| 失败重试次数 | 3 | 请求失败后的重试次数；`0` 仍尝试一次 |
| 保存已下载视频 | 关 | 开启后下载的视频保存在宿主分配的插件数据目录的 `videos` 下；默认使用临时目录，完成后删除 |

- 10 MiB 以内通过 SDK 直接发送 MP4 字节；10～50 MiB 使用 MaiBot 文件服务上传后把临时下载地址交给适配器，**不需要与 NapCat 共享文件夹**。
- 文件服务未开启时会提示具体配置错误；启用后仍应确认 `public_base_url` 可从 NapCat/OneBot 适配器所在容器的网络访问。文件服务或适配器不支持时会自动改发原视频链接。
- 为适配 MaiBot 的消息大小限制，超过直发大小时发送原视频链接，不沿用 AstrBot 的大文件上传接口。下载失败或适配器返回发送失败也会给出原链接。若平台只显示占位符但返回成功，可调整超时长处理方式或减少直接发送大小上限。
- 图片菜单发送失败时退回文字列表。没有抖音 Cookie 时，B 站仍可独立使用；若抖音持续无结果，请检查 Cookie 是否有效及平台访问状态。
- 配置重新加载会取消当前插件的待选菜单和下载，无须重启其它服务。

## 来源与许可

本插件由饰乐（Zhalstar）的 AstrBot 原作 [`astrbot_plugin_search_video`](https://github.com/Zhalstar/astrbot_plugin_search_video) v1.4.2 适配而来，并非原作者发布的官方 MaiBot 版本。  
MaiBot 适配部分保留了原作的 AGPL-3.0 许可证、字体和图标，完整许可文本见 `LICENSE`。
