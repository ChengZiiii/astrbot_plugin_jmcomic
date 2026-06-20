"""
JMComic漫画下载插件
支持漫画搜索、下载、查看等功能

命令列表:
/jm help - 显示帮助信息
/jm download <id> - 下载漫画
/jm search <keyword> - 搜索漫画
/jm info <id> - 查看漫画详情
/jm list - 查看已下载列表
"""

import asyncio
import datetime
import inspect
import json
import re
import secrets
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.message_components import File
from astrbot.api.star import Context, Star, StarTools, register


@register(
    "JMComic",
    "Soren",
    "JMComic漫画下载插件，支持搜索、下载、查看等功能",
    "1.1.0",
    "https://github.com/hect0x7/JMComic-Crawler-Python",
)
class JMComicPlugin(Star):
    """JMComic插件主类"""

    SEARCH_ERROR_PREFIX = "__SEARCH_ERROR__"
    SEARCH_PAGE_SIZE = 10

    def __init__(self, context: Context, config: dict[str, Any] | None = None):
        super().__init__(context)
        self.context = context
        self.config = config or {}
        self._search_sessions: dict[str, dict[str, Any]] = {}

        # 数据存储路径
        data_dir = StarTools.get_data_dir("astrbot_plugin_jmcomic")
        self.downloads_dir = Path(str(data_dir)) / "downloads"
        self.downloads_dir.mkdir(parents=True, exist_ok=True)

        # JMComic客户端（延迟初始化）
        self._client = None
        self._option = None

        logger.info("JMComic插件已加载")

    def _get_option(self):
        """获取JMComic配置（延迟初始化）"""
        if self._option is None:
            try:
                import jmcomic

                # 使用默认配置（包含正确的 api 域名）
                self._option = jmcomic.JmOption.default()

                # 配置客户端类型为 api（APP端，内置反爬绕过）
                self._option.client.impl = "api"
                # 不覆盖域名，使用 jmcomic 内置的 api 域名

                proxies = self._get_proxy_config()
                if proxies:
                    self._option.client.postman.meta_data.proxies = proxies
                    masked_proxies = {
                        key: self._mask_proxy_for_log(value)
                        for key, value in proxies.items()
                    }
                    logger.info(f"JMComic代理已启用: {masked_proxies}")
                else:
                    logger.info("JMComic代理未启用，使用直连模式")

                # 重试次数
                self._option.client.retry_times = 5

                # 下载配置
                self._option.download.cache = True
                self._option.download.image.suffix = ".jpg"

                logger.info("JMComic配置初始化成功 (api 客户端)")
            except ImportError:
                logger.error("jmcomic库未安装，请执行: pip install jmcomic")
                return None
            except Exception as e:
                logger.error(f"JMComic配置初始化失败: {e}")
                return None
        return self._option

    def _get_client(self):
        """获取JMComic客户端（延迟初始化）"""
        if self._client is None:
            option = self._get_option()
            if option is None:
                return None
            try:
                self._client = option.build_jm_client()
                logger.info("JMComic客户端初始化成功")
            except Exception as e:
                logger.error(f"JMComic客户端初始化失败: {e}")
                return None
        return self._client

    @staticmethod
    def _to_bool(value: Any, default: bool = False) -> bool:
        """将配置值转换为布尔值"""
        if value is None:
            return default

        if isinstance(value, bool):
            return value

        if isinstance(value, str):
            value = value.strip().lower()
            if value in {"1", "true", "yes", "on", "enabled"}:
                return True
            if value in {"0", "false", "no", "off", "disabled"}:
                return False

        return bool(value)

    @staticmethod
    def _normalize_proxy_url(proxy_url: Any) -> str | None:
        """规范化代理地址"""
        if proxy_url is None:
            return None

        proxy_text = str(proxy_url).strip()
        if not proxy_text:
            return None

        if "://" not in proxy_text:
            proxy_text = f"http://{proxy_text}"

        return proxy_text

    @staticmethod
    def _mask_proxy_for_log(proxy_url: str) -> str:
        """隐藏代理地址中的敏感信息"""
        scheme, sep, rest = proxy_url.partition("://")
        if not sep:
            return proxy_url

        if "@" not in rest:
            return proxy_url

        _, _, host_part = rest.rpartition("@")
        return f"{scheme}://***@{host_part}"

    def _get_proxy_config(self) -> dict[str, str]:
        """读取插件代理配置"""
        proxy_enabled = self._to_bool(self.config.get("proxy_enabled"), True)
        if not proxy_enabled:
            return {}

        proxy_url = self._normalize_proxy_url(
            self.config.get("proxy_url", "http://127.0.0.1:7897")
        )
        http_proxy = self._normalize_proxy_url(self.config.get("http_proxy"))
        https_proxy = self._normalize_proxy_url(self.config.get("https_proxy"))

        proxies = {}
        if proxy_url is not None:
            proxies["http"] = proxy_url
            proxies["https"] = proxy_url
        else:
            if http_proxy is not None:
                proxies["http"] = http_proxy
            if https_proxy is not None:
                proxies["https"] = https_proxy

        return proxies

    def _get_allowed_chat_ids(self) -> set[str]:
        """读取允许使用 /jm 的目标白名单

        优先按 list 类型读取（AstrBot WebUI 会以原生 Python list 形式注入）；
        同时兼容历史 string 配置或旧字段 allowed_jm_chat_ids，便于平滑迁移。
        """
        raw_value = self.config.get("jm_target_whitelist")

        # 主路径：list 类型（AstrBot 会把 _conf_schema.json 中 type=list 的字段
        # 作为原生 Python list 直接传给插件 config，无需自行解析）
        if isinstance(raw_value, list):
            return {str(item).strip() for item in raw_value if str(item).strip()}

        # 兼容路径：旧版 string 配置 / allowed_jm_chat_ids 字段
        legacy_value = raw_value if raw_value is not None else self.config.get("allowed_jm_chat_ids", "")
        if legacy_value is None:
            return set()

        text = str(legacy_value).strip()
        if not text:
            return set()

        return {item.strip() for item in text.replace("\n", ",").split(",") if item.strip()}

    def _is_jm_chat_allowed(self, event: AstrMessageEvent) -> bool:
        """检查当前会话是否被允许使用 /jm 命令

        放行规则（任一命中即放行）：
        1. 管理员（AstrBot 平台配置的 admins_id）始终放行，私聊与群聊一致
        2. 白名单为空 → 不限制，所有会话放行
        3. 当前会话命中白名单（群号 / QQ 号 / 完整会话标识）
        """
        # 1. 管理员始终放行
        try:
            if event.is_admin():
                return True
        except Exception as e:
            logger.debug(f"调用 event.is_admin() 失败，回退到白名单校验: {e}")

        allowed_ids = self._get_allowed_chat_ids()
        if not allowed_ids:
            return True

        candidate_ids: list[str] = []
        seen_candidates: set[str] = set()

        def append_candidate(candidate: str) -> None:
            if candidate and candidate not in seen_candidates:
                seen_candidates.add(candidate)
                candidate_ids.append(candidate)

        group_id = event.get_group_id()
        if group_id:
            append_candidate(str(group_id))

        session_id = getattr(event, "unified_msg_origin", None)
        if session_id:
            session_text = str(session_id)
            append_candidate(session_text)

            for numeric_id in re.findall(r"\d+", session_text):
                append_candidate(numeric_id)

        # 同时把发送者 ID 作为候选，便于直接按 QQ 号放行管理员或私聊用户
        try:
            sender_id = event.get_sender_id()
        except Exception:
            sender_id = ""
        if sender_id:
            append_candidate(str(sender_id))

        for candidate_id in candidate_ids:
            if candidate_id in allowed_ids:
                return True

        logger.warning(
            f"JMComic 命令被会话白名单拦截: unified_msg_origin={session_id}, "
            f"group_id={group_id}, sender_id={sender_id}, allowed_ids={sorted(allowed_ids)}"
        )
        return False

    def _is_auto_send_pdf_enabled(self) -> bool:
        """是否启用自动生成并发送PDF"""
        return self._to_bool(self.config.get("auto_send_pdf"), True)

    def _is_pdf_compression_enabled(self) -> bool:
        """是否启用 PDF 图片压缩"""
        return self._to_bool(self.config.get("pdf_compress_images"), False)

    def _is_pdf_encryption_enabled(self) -> bool:
        """是否启用 PDF 随机密码加密"""
        return self._to_bool(self.config.get("pdf_encrypt_enabled"), False)

    def _get_pdf_image_quality(self) -> int:
        """获取 PDF 图片压缩质量"""
        raw_value = self.config.get("pdf_image_quality", "85")
        try:
            quality = int(str(raw_value).strip())
        except (TypeError, ValueError):
            quality = 85

        return max(1, min(95, quality))

    def _should_force_regenerate_pdf(self) -> bool:
        """是否需要强制重新生成 PDF"""
        return self._is_pdf_compression_enabled()

    @staticmethod
    def _normalize_title(title: Any) -> str:
        """规范化标题字段"""
        if title is None:
            return "未知标题"

        title_text = str(title).strip()
        return title_text or "未知标题"

    @staticmethod
    def _truncate_text(text: str, limit: int) -> str:
        """截断文本，避免消息过长"""
        if len(text) <= limit:
            return text

        return text[:limit].rstrip() + "..."

    @staticmethod
    def _normalize_author(author: Any) -> str:
        """规范化作者字段"""
        if not author:
            return "未知作者"

        if isinstance(author, (list, tuple, set)):
            author_list = [str(item).strip() for item in author if str(item).strip()]
            return ", ".join(author_list) if author_list else "未知作者"

        author_text = str(author).strip()
        if not author_text or author_text.lower() == "default_author":
            return "未知作者"

        return author_text

    @staticmethod
    def _normalize_tags(tags: Any) -> str:
        """规范化标签字段"""
        if not tags:
            return "无"

        if isinstance(tags, str):
            return tags.strip() or "无"

        if isinstance(tags, (list, tuple, set)):
            tag_list = [str(item).strip() for item in tags if str(item).strip()]
            return ", ".join(tag_list) if tag_list else "无"

        return str(tags).strip() or "无"

    @staticmethod
    def _normalize_description(description: Any) -> str:
        """规范化简介字段"""
        if description is None:
            return "无简介"

        description_text = str(description).strip()
        return description_text or "无简介"

    @staticmethod
    def _normalize_optional_text(value: Any) -> str | None:
        """规范化可选文本字段"""
        if value is None:
            return None

        if isinstance(value, dict):
            preferred_keys = ("title", "name", "label", "text", "value")
            for key in preferred_keys:
                text = value.get(key)
                if text is not None and str(text).strip():
                    return str(text).strip()

            parts = [
                str(item).strip()
                for item in value.values()
                if item is not None and str(item).strip()
            ]
            joined = " / ".join(parts)
            return joined or None

        if isinstance(value, (list, tuple, set)):
            text = ", ".join(str(item).strip() for item in value if str(item).strip())
        else:
            text = str(value).strip()

        return text or None

    @staticmethod
    def _normalize_search_date(value: Any) -> str | None:
        """规范化搜索结果中的日期字段"""
        if value is None or value == "":
            return None

        if isinstance(value, (int, float)):
            timestamp = float(value)
        elif isinstance(value, str) and value.strip().isdigit():
            timestamp = float(value.strip())
        else:
            text = JMComicPlugin._normalize_optional_text(value)
            return text

        if timestamp <= 0:
            return None

        try:
            return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return str(int(timestamp))

    @staticmethod
    def _normalize_positive_int(value: Any) -> int:
        """规范化正整数统计字段"""
        try:
            if value is None or value == "":
                return 0
            return max(int(value), 0)
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _compute_display_page_count(cls, total: int) -> int:
        """按插件展示页大小计算总页数"""
        if total <= 0:
            return 0
        return (total + cls.SEARCH_PAGE_SIZE - 1) // cls.SEARCH_PAGE_SIZE

    @staticmethod
    def _pick_search_field(source: Any, *keys: str) -> Any:
        """从 dict 或对象中按优先级提取搜索字段"""
        for key in keys:
            if isinstance(source, dict):
                if key in source:
                    value = source.get(key)
                    if value is not None and value != "":
                        return value
                continue

            if hasattr(source, key):
                value = getattr(source, key)
                if value is not None and value != "":
                    return value

        return None

    def _build_search_result_item(self, album_id: Any, album_info: Any) -> dict[str, Any]:
        """构造统一的搜索结果项"""
        title = self._normalize_title(
            self._pick_search_field(album_info, "name", "title")
        )
        author = self._normalize_author(
            self._pick_search_field(album_info, "author", "authors", "artist")
        )
        tags = self._normalize_tags(
            self._pick_search_field(album_info, "tags", "tag_list", "label_list")
        )
        category = self._normalize_optional_text(
            self._pick_search_field(
                album_info,
                "category_name",
                "category",
                "main_category",
                "main_tag_name",
            )
        )
        sub_category = self._normalize_optional_text(
            self._pick_search_field(
                album_info,
                "sub_category_name",
                "sub_category",
                "subcategory",
            )
        )
        pub_date = self._normalize_search_date(
            self._pick_search_field(
                album_info,
                "pub_date",
                "publish_date",
                "update_at",
                "created_at",
            )
        )

        return {
            "id": str(album_id) if album_id else "未知",
            "title": title,
            "author": author,
            "tags": tags,
            "category": category,
            "sub_category": sub_category,
            "pub_date": pub_date,
            "chapter_count": self._normalize_positive_int(
                self._pick_search_field(album_info, "chapter_count", "episode_count")
            ),
            "page_count": self._normalize_positive_int(
                self._pick_search_field(album_info, "page_count", "image_count", "images_count")
            ),
            "likes": self._normalize_positive_int(
                self._pick_search_field(album_info, "likes", "like_count")
            ),
            "views": self._normalize_positive_int(
                self._pick_search_field(album_info, "views", "view_count")
            ),
        }

    def _get_search_session_key(self, event: AstrMessageEvent) -> str:
        """获取搜索会话缓存键"""
        session_id = getattr(event, "unified_msg_origin", None)
        if session_id:
            return str(session_id)

        group_id = event.get_group_id()
        if group_id:
            return f"group:{group_id}"

        sender_id = event.get_sender_id()
        if sender_id:
            return f"sender:{sender_id}"

        return "global"

    def _save_search_session(self, event: AstrMessageEvent, payload: dict[str, Any]) -> None:
        """保存最近一次搜索状态"""
        self._search_sessions[self._get_search_session_key(event)] = payload

    def _load_search_session(self, event: AstrMessageEvent) -> dict[str, Any] | None:
        """读取最近一次搜索状态"""
        return self._search_sessions.get(self._get_search_session_key(event))

    @staticmethod
    def _parse_search_keyword_and_page(raw_keyword: str) -> tuple[str, int]:
        """解析搜索关键词及可选页码参数"""
        keyword = raw_keyword.strip()
        page = 1

        patterns = [
            r"^(?P<keyword>.+?)\s+--page(?:=|\s+)(?P<page>\d+)\s*$",
            r"^(?P<keyword>.+?)\s+-p\s+(?P<page>\d+)\s*$",
        ]
        for pattern in patterns:
            match = re.match(pattern, keyword, re.IGNORECASE)
            if match:
                keyword = match.group("keyword").strip()
                page = max(int(match.group("page")), 1)
                break

        return keyword, page

    def _format_search_results(self, keyword: str, search_result: dict[str, Any]) -> str:
        """格式化搜索结果文本"""
        items = search_result.get("items", [])
        page = int(search_result.get("page", 1))
        page_count = search_result.get("page_count")
        total = search_result.get("total")
        page_size = self.SEARCH_PAGE_SIZE

        header_parts = [f"第 {page} 页"]
        if page_count:
            header_parts.append(f"共 {page_count} 页")
        if total:
            header_parts.append(f"共 {total} 条")

        text = f'🔍 搜索 "{keyword}" 的结果（{" | ".join(header_parts)}）:\n\n'
        start_index = (page - 1) * page_size
        for i, item in enumerate(items, 1):
            display_index = start_index + i
            text += f"{display_index}. {item['title']}\n"

            core_parts = [f"ID: {item['id']}"]
            if item.get("author") and item["author"] != "未知作者":
                core_parts.append(f"作者: {item['author']}")
            text += f"   {' | '.join(core_parts)}\n"

            stats_parts = []
            if item.get("chapter_count"):
                stats_parts.append(f"章节: {item['chapter_count']}")
            if item.get("page_count"):
                stats_parts.append(f"页数: {item['page_count']}")
            if item.get("likes"):
                stats_parts.append(f"点赞: {item['likes']}")
            if item.get("views"):
                stats_parts.append(f"浏览: {item['views']}")
            if item.get("pub_date"):
                stats_parts.append(f"日期: {item['pub_date']}")
            if stats_parts:
                text += f"   {' | '.join(stats_parts)}\n"

            category_parts = []
            if item.get("category"):
                category_parts.append(item["category"])
            if item.get("sub_category"):
                category_parts.append(item["sub_category"])
            if category_parts:
                text += f"   分类: {' / '.join(category_parts)}\n"

            tags = item.get("tags", "无")
            if tags != "无":
                text += f"   标签: {self._truncate_text(tags, 80)}\n"

            text += "\n"

        text += "💡 使用 /jm download <id> 下载漫画\n"
        text += "💡 使用 /jm search-next /jm search-prev /jm search-page <页码> 翻页"
        return text

    def _build_download_success_message(self, result: dict[str, Any]) -> str:
        """构造下载成功提示，根据配置动态组装，避免暴露本地路径"""
        # 基础提示
        message = "✅ 漫画下载完成!\n"

        # 1. 标题
        message += f"📖 {result.get('title', '未知标题')}\n"

        # 2. 核心信息行 (ID / Author / Chapters)
        core_parts = []
        if self.config.get("download_msg_show_id", True):
            core_parts.append(f"🆔 {result.get('id', '?')}")
        if self.config.get("download_msg_show_author", True):
            core_parts.append(f"👤 {result.get('author', '未知作者')}")
        if self.config.get("download_msg_show_chapter_count", True):
            core_parts.append(f"📝 {result.get('chapter_count', 0)}章")
        if core_parts:
            message += " | ".join(core_parts) + "\n"

        # 3. 扩展统计行 (Page Count / Likes / Views / Pub Date)
        ext_parts = []
        if self.config.get("download_msg_show_page_count", True):
            page_count = result.get("page_count")
            if page_count:
                ext_parts.append(f"📃 {page_count}页")
        if self.config.get("download_msg_show_likes", True):
            likes = result.get("likes")
            if likes:
                ext_parts.append(f"👍 {likes}")
        if self.config.get("download_msg_show_views", True):
            views = result.get("views")
            if views:
                ext_parts.append(f"👁️ {views}")
        if self.config.get("download_msg_show_pub_date", True):
            pub_date = result.get("pub_date")
            if pub_date and pub_date != "未知日期":
                ext_parts.append(f"📅 {pub_date}")
        if ext_parts:
            message += " | ".join(ext_parts) + "\n"

        # 4. 标签 (带截断)
        if self.config.get("download_msg_show_tags", True):
            tags = result.get("tags")
            if tags and tags != "无":
                limit = int(self.config.get("download_msg_tag_limit", 5))
                tag_str = tags if limit == 0 else self._truncate_text(tags, limit * 10)
                message += f"🏷️ {tag_str}\n"

        # 5. 简介 (带截断)
        if self.config.get("download_msg_show_description", True):
            desc = result.get("description")
            if desc and desc != "无简介":
                limit = int(self.config.get("download_msg_description_limit", 120))
                if limit > 0:
                    desc = self._truncate_text(desc, limit)
                message += f"📄 简介: {desc}\n"

        # 6. PDF 状态
        if result.get("pdf_generated"):
            pdf_msg = "\n📄 PDF 已生成"
            if result.get("pdf_sent"):
                pdf_msg += "并发送"
            message += pdf_msg
        elif result.get("pdf_error"):
            message += f"\n⚠️ PDF 处理失败: {result['pdf_error']}"

        return message.strip()

    def _build_pdf_success_message(self, title: str, pdf_generated: bool) -> str:
        """构造 PDF 处理成功提示"""
        message = f"📄 PDF 已准备完成\n📖 标题: {title}"
        if pdf_generated:
            message += "\n🆕 已重新生成 PDF"
        return message

    def _build_pdf_password_message(self, password: str) -> str:
        """构造 PDF 密码提示文本"""
        return f"🔐 本次 PDF 打开密码: {password}"

    def _get_album_dir(self, album_id: str) -> Path:
        """获取漫画本地目录"""
        return self.downloads_dir / album_id

    def _is_downloaded_album(self, album_id: str) -> bool:
        """判断漫画是否已下载到本地"""
        save_dir = self._get_album_dir(album_id)
        if not save_dir.exists() or not save_dir.is_dir():
            return False

        if (save_dir / "info.json").exists():
            return True

        image_suffixes = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
        for path in save_dir.rglob("*"):
            if path.is_file() and path.suffix.lower() in image_suffixes:
                return True

        return False

    def _find_existing_pdf(self, search_dir: Path) -> Path | None:
        """递归查找已存在的 PDF 文件"""
        if not search_dir.exists():
            return None

        pdf_files = sorted(search_dir.rglob("*.pdf"), key=lambda item: str(item))
        if not pdf_files:
            return None

        return pdf_files[0]

    def _load_local_album_info(self, album_id: str) -> dict[str, Any]:
        """读取本地缓存的漫画信息"""
        save_dir = self._get_album_dir(album_id)
        info_file = save_dir / "info.json"
        if info_file.exists():
            with open(info_file, "r", encoding="utf-8") as f:
                return json.load(f)

        return {
            "id": album_id,
            "title": album_id,
            "author": "未知作者",
            "chapter_count": 0,
            "page_count": 0,
            "tags": "无",
            "description": "无简介",
            "likes": 0,
            "views": 0,
            "pub_date": "未知日期",
        }

    @staticmethod
    def _local_album_info_needs_refresh(info: dict[str, Any]) -> bool:
        """判断本地缓存信息是否仍为旧结构或缺少关键元数据"""
        required_keys = {
            "title",
            "author",
            "chapter_count",
            "page_count",
            "tags",
            "description",
            "likes",
            "views",
            "pub_date",
        }
        return not required_keys.issubset(info.keys())

    def _refresh_local_album_info(self, album_id: str) -> dict[str, Any] | None:
        """刷新并持久化本地漫画元数据"""
        info = self._sync_get_info(album_id)
        if info is None:
            return None

        save_dir = self._get_album_dir(album_id)
        save_dir.mkdir(parents=True, exist_ok=True)
        with open(save_dir / "info.json", "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=2)

        return info

    @staticmethod
    def _get_pdf_password_meta_path(save_dir: Path) -> Path:
        """获取 PDF 密码元数据文件路径"""
        return save_dir / "pdf" / "password_meta.json"

    def _save_pdf_password_meta(self, save_dir: Path, pdf_path: Path, password: str) -> None:
        """保存 PDF 密码元数据"""
        meta_path = self._get_pdf_password_meta_path(save_dir)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "pdf_name": pdf_path.name,
            "password": password,
            "file_size": pdf_path.stat().st_size,
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

    def _load_pdf_password_meta(self, save_dir: Path, pdf_path: Path) -> str | None:
        """读取 PDF 密码元数据"""
        meta_path = self._get_pdf_password_meta_path(save_dir)
        if not meta_path.exists():
            return None

        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception as e:
            logger.warning(f"读取 PDF 密码元数据失败: {e}")
            return None

        if meta.get("pdf_name") != pdf_path.name:
            return None

        try:
            if meta.get("file_size") != pdf_path.stat().st_size:
                return None
        except OSError:
            return None

        password = meta.get("password")
        if not password:
            return None

        return str(password)

    def _prepare_local_pdf_result(
        self,
        album_id: str,
        force_regenerate_pdf: bool = False,
    ) -> dict[str, Any]:
        """为本地已下载漫画准备 PDF 结果（包含完整元数据）"""
        save_dir = self._get_album_dir(album_id)
        info = self._load_local_album_info(album_id)
        if self._local_album_info_needs_refresh(info):
            refreshed_info = self._refresh_local_album_info(album_id)
            if refreshed_info is not None:
                info = refreshed_info

        should_regenerate_pdf = force_regenerate_pdf or self._should_force_regenerate_pdf()
        pdf_path = None if should_regenerate_pdf else self._find_existing_pdf(save_dir)
        pdf_generated = False
        pdf_password = None

        if pdf_path is None:
            pdf_path = self._export_pdf_fallback(
                save_dir,
                str(info.get("title", album_id)),
            )
            pdf_generated = True

            if self._is_pdf_encryption_enabled():
                pdf_password = self._generate_pdf_password()
                pdf_path = self._encrypt_pdf_file(pdf_path, pdf_password)
                self._save_pdf_password_meta(save_dir, pdf_path, pdf_password)
        elif self._is_pdf_encryption_enabled():
            pdf_password = self._load_pdf_password_meta(save_dir, pdf_path)

        # 构建完整的返回结果，包含所有元数据
        return {
            "success": True,
            "id": album_id,
            "title": info.get("title", "未知标题"),
            "author": info.get("author", "未知作者"),
            "chapter_count": info.get("chapter_count", 0),
            "page_count": info.get("page_count", 0),
            "tags": info.get("tags", "无"),
            "description": info.get("description", "无简介"),
            "likes": info.get("likes", 0),
            "views": info.get("views", 0),
            "pub_date": info.get("pub_date", "未知日期"),
            "pdf_generated": pdf_generated,
            "pdf_sent": True,
            "pdf_path": str(pdf_path),
            "pdf_password": pdf_password,
            "pdf_error": None,
            "reused_local": True,
        }

    def _send_pdf_result(self, event: AstrMessageEvent, pdf_path: str) -> MessageEventResult:
        """发送 PDF 文件消息"""
        return event.chain_result(
            [
                File(
                    name=Path(pdf_path).name,
                    file=pdf_path,
                )
            ]
        )

    @staticmethod
    def _generate_pdf_password(length: int = 4) -> str:
        """生成 PDF 随机密码"""
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        return "".join(secrets.choice(alphabet) for _ in range(length))

    def _encrypt_pdf_file(self, pdf_path: Path, password: str) -> Path:
        """为 PDF 添加打开密码"""
        from pypdf import PdfReader, PdfWriter

        temp_path = pdf_path.with_name(f"{pdf_path.stem}.encrypted{pdf_path.suffix}")
        reader = PdfReader(str(pdf_path))
        writer = PdfWriter()

        for page in reader.pages:
            writer.add_page(page)

        writer.encrypt(password)

        with open(temp_path, "wb") as f:
            writer.write(f)

        temp_path.replace(pdf_path)
        return pdf_path

    def _sanitize_pdf_stem(self, title: str) -> str:
        """清理 PDF 文件名，避免非法字符"""
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", title).strip()
        return safe_title or "jmcomic_album"

    def _export_pdf_fallback(self, save_dir: Path, title: str) -> Path:
        """兜底导出 PDF，直接合并本地图片"""
        import io
        from PIL import Image

        image_suffixes = {".jpg", ".jpeg", ".png", ".webp"}
        image_files = sorted(
            [
                path for path in save_dir.rglob("*")
                if path.is_file() and path.suffix.lower() in image_suffixes
            ],
            key=lambda item: str(item),
        )
        if not image_files:
            raise RuntimeError("本地未找到可用于合并 PDF 的图片文件")

        pdf_dir = save_dir / "pdf"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = pdf_dir / f"{self._sanitize_pdf_stem(title)}.pdf"

        compress_images = self._is_pdf_compression_enabled()
        quality = self._get_pdf_image_quality()

        try:
            import img2pdf

            if compress_images:
                compressed_images = []
                for image_path in image_files:
                    with Image.open(image_path) as img:
                        if img.mode != "RGB":
                            img = img.convert("RGB")

                        buffer = io.BytesIO()
                        img.save(
                            buffer,
                            format="JPEG",
                            quality=quality,
                            optimize=True,
                        )
                        compressed_images.append(buffer.getvalue())

                with open(pdf_path, "wb") as f:
                    f.write(img2pdf.convert(compressed_images))
            else:
                with open(pdf_path, "wb") as f:
                    f.write(img2pdf.convert([str(path) for path in image_files]))
        except ImportError:
            from PIL import Image

            image_objects = []
            try:
                for image_path in image_files:
                    with Image.open(image_path) as img:
                        if img.mode != "RGB":
                            img = img.convert("RGB")

                        if compress_images:
                            buffer = io.BytesIO()
                            img.save(
                                buffer,
                                format="JPEG",
                                quality=quality,
                                optimize=True,
                            )
                            buffer.seek(0)
                            compressed_img = Image.open(buffer).convert("RGB")
                            image_objects.append(compressed_img.copy())
                            compressed_img.close()
                            buffer.close()
                        else:
                            image_objects.append(img.copy())

                if not image_objects:
                    raise RuntimeError("图片读取失败，无法生成 PDF")

                first_image, rest_images = image_objects[0], image_objects[1:]
                first_image.save(
                    pdf_path,
                    save_all=True,
                    append_images=rest_images,
                )
            finally:
                for img in image_objects:
                    try:
                        img.close()
                    except Exception:
                        pass

        return pdf_path

    def _extract_search_error(self, results: dict[str, Any]) -> str | None:
        """从搜索结果中提取错误信息"""
        error = results.get("error")
        if error:
            return str(error)
        return None

    def _build_search_kwargs(self, jmcomic_module, client: Any, page: int) -> dict[str, Any]:
        """根据 jmcomic 版本构建搜索参数"""
        search_signature = inspect.signature(type(client).search)
        kwargs = {
            "page": max(page, 1),
            "main_tag": 0,
            "order_by": "mr",
            "time": "a",
        }

        if "category" in search_signature.parameters:
            kwargs["category"] = jmcomic_module.JmMagicConstants.CATEGORY_ALL

        if "sub_category" in search_signature.parameters:
            kwargs["sub_category"] = None

        return kwargs

    @staticmethod
    def _extract_search_content(result: Any) -> list[Any]:
        """提取搜索结果内容列表"""
        return list(getattr(result, "content", []) or [])

    def _fetch_search_page(self, client: Any, jmcomic_module: Any, keyword: str, page: int) -> Any:
        """请求 jmcomic 源搜索页"""
        search_kwargs = self._build_search_kwargs(jmcomic_module, client, page)
        return client.search(keyword, **search_kwargs)

    # ==================== 命令组 ====================

    @filter.command_group("jm")
    def jm(self):
        """JMComic漫画插件命令组 /jm"""
        pass

    @jm.command("help", priority=10)
    async def jm_help(
        self, event: AstrMessageEvent
    ) -> AsyncGenerator[MessageEventResult, None]:
        """显示帮助信息"""
        if not self._is_jm_chat_allowed(event):
            yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
            return

        help_text = """📚 JMComic 漫画插件 - 命令帮助

🎮 基础命令:
/jm help - 显示此帮助信息
/jm download <id> - 下载漫画（支持专辑ID，下载后自动尝试发送PDF）
/jm download-re <id> - 强制重新下载漫画并按当前配置处理 PDF
/jm pdf <id> - 发送本地已下载漫画的 PDF
/jm pdf-re <id> - 强制重新生成本地漫画 PDF 并发送
/jm search <keyword> [--page N] - 搜索漫画
/jm search-next - 查看下一页搜索结果
/jm search-prev - 查看上一页搜索结果
/jm search-page <页码> - 跳转到指定搜索页
/jm info <id> - 查看漫画详情
/jm list - 查看已下载列表

📝 命令别名:
/jm dl = /jm download
/jm dlr = /jm download-re
/jm p = /jm pdf
/jm pr = /jm pdf-re
/jm s = /jm search
/jm sp = /jm search-page
/jm i = /jm info
/jm ls = /jm list

🔐 PDF 加密说明:
- 若在插件配置中启用 PDF 加密，新生成或重新生成的 PDF 会附带随机 4 位密码
- 发送 PDF 后，插件会额外发送一条单独消息提示本次密码
- 若复用了已加密 PDF 且本地密码元数据仍有效，插件也会再次提示对应密码
- 若密码元数据丢失或失配，可使用 /jm pdf-re <id> 重新生成并刷新密码

🔒 访问控制说明:
- 管理员（AstrBot admins_id）始终可用 /jm，私聊与群聊一致，无需额外配置
- 普通会话需在插件配置 jm_target_whitelist 中放行，默认空列表即不限制
- 可填入群号、QQ 号或完整会话标识；填入后仅这些来源可以使用 /jm

💡 使用示例:
/jm download 12345
/jm download-re 12345
/jm pdf 12345
/jm pdf-re 12345
/jm search 海贼王
/jm search 海贼王 --page 2
/jm search-next
/jm search-page 3
/jm info 12345"""
        yield event.plain_result(help_text)

    @jm.command("download", aliases=["dl"], priority=10)
    async def jm_download(
        self, event: AstrMessageEvent, album_id: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """下载漫画"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            album_id = album_id.strip()
            if not album_id.isdigit():
                yield event.plain_result("❌ 漫画ID必须是数字")
                return

            client = self._get_client()
            if client is None:
                yield event.plain_result(
                    "❌ JMComic客户端初始化失败，请检查日志"
                )
                return

            # 发送下载中提示
            yield event.plain_result(f"⏳ 开始下载漫画 {album_id}...")

            # 异步下载
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, self._sync_download, album_id
            )

            if result["success"]:
                yield event.plain_result(
                    self._build_download_success_message(result)
                )

                pdf_path = result.get("pdf_path")
                if pdf_path:
                    yield self._send_pdf_result(event, pdf_path)

                    pdf_password = result.get("pdf_password")
                    if pdf_password:
                        yield event.plain_result(
                            self._build_pdf_password_message(pdf_password)
                        )
            else:
                yield event.plain_result(f"❌ 下载失败: {result['error']}")

        except Exception as e:
            logger.error(f"下载漫画失败: {e}")
            yield event.plain_result(f"❌ 下载失败: {str(e)}")

    @jm.command("download-re", aliases=["dlr"], priority=10)
    async def jm_download_re(
        self, event: AstrMessageEvent, album_id: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """强制重新下载漫画"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            album_id = album_id.strip()
            if not album_id.isdigit():
                yield event.plain_result("❌ 漫画ID必须是数字")
                return

            client = self._get_client()
            if client is None:
                yield event.plain_result(
                    "❌ JMComic客户端初始化失败，请检查日志"
                )
                return

            yield event.plain_result(f"⏳ 开始强制重新下载漫画 {album_id}...")

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, self._sync_download, album_id, True
            )

            if result["success"]:
                yield event.plain_result(
                    self._build_download_success_message(result)
                )

                pdf_path = result.get("pdf_path")
                if pdf_path:
                    yield self._send_pdf_result(event, pdf_path)

                    pdf_password = result.get("pdf_password")
                    if pdf_password:
                        yield event.plain_result(
                            self._build_pdf_password_message(pdf_password)
                        )
            else:
                yield event.plain_result(f"❌ 下载失败: {result['error']}")

        except Exception as e:
            logger.error(f"强制重新下载漫画失败: {e}")
            yield event.plain_result(f"❌ 下载失败: {str(e)}")

    @jm.command("search", aliases=["s"], priority=10)
    async def jm_search(
        self, event: AstrMessageEvent, keyword: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """搜索漫画"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            client = self._get_client()
            if client is None:
                yield event.plain_result("❌ JMComic客户端初始化失败")
                return

            keyword, page = self._parse_search_keyword_and_page(keyword)
            if not keyword:
                yield event.plain_result("❌ 请输入要搜索的关键词")
                return

            message = await self._perform_search(event, keyword, page)
            yield event.plain_result(message)

        except Exception as e:
            logger.error(f"搜索失败: {e}")
            yield event.plain_result(f"❌ 搜索失败: {str(e)}")

    @jm.command("search-next", priority=10)
    async def jm_search_next(
        self, event: AstrMessageEvent
    ) -> AsyncGenerator[MessageEventResult, None]:
        """查看下一页搜索结果"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            search_state = self._load_search_session(event)
            if search_state is None:
                yield event.plain_result("❌ 当前会话还没有可翻页的搜索记录，请先使用 /jm search")
                return

            current_page = int(search_state.get("page", 1))
            page_count = int(search_state.get("page_count") or 0)
            if page_count and current_page >= page_count:
                yield event.plain_result("❌ 已经是最后一页了")
                return

            message = await self._perform_search(
                event,
                str(search_state["keyword"]),
                current_page + 1,
            )
            yield event.plain_result(message)

        except Exception as e:
            logger.error(f"搜索下一页失败: {e}")
            yield event.plain_result(f"❌ 搜索下一页失败: {str(e)}")

    @jm.command("search-prev", priority=10)
    async def jm_search_prev(
        self, event: AstrMessageEvent
    ) -> AsyncGenerator[MessageEventResult, None]:
        """查看上一页搜索结果"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            search_state = self._load_search_session(event)
            if search_state is None:
                yield event.plain_result("❌ 当前会话还没有可翻页的搜索记录，请先使用 /jm search")
                return

            current_page = int(search_state.get("page", 1))
            if current_page <= 1:
                yield event.plain_result("❌ 已经是第一页了")
                return

            message = await self._perform_search(
                event,
                str(search_state["keyword"]),
                current_page - 1,
            )
            yield event.plain_result(message)

        except Exception as e:
            logger.error(f"搜索上一页失败: {e}")
            yield event.plain_result(f"❌ 搜索上一页失败: {str(e)}")

    @jm.command("search-page", aliases=["sp"], priority=10)
    async def jm_search_page(
        self, event: AstrMessageEvent, page: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """跳转到指定搜索页"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            if not page.strip().isdigit():
                yield event.plain_result("❌ 页码必须是正整数")
                return

            target_page = max(int(page.strip()), 1)
            search_state = self._load_search_session(event)
            if search_state is None:
                yield event.plain_result("❌ 当前会话还没有可翻页的搜索记录，请先使用 /jm search")
                return

            page_count = int(search_state.get("page_count") or 0)
            if page_count and target_page > page_count:
                yield event.plain_result(f"❌ 页码超出范围，当前最多只有 {page_count} 页")
                return

            message = await self._perform_search(
                event,
                str(search_state["keyword"]),
                target_page,
            )
            yield event.plain_result(message)

        except Exception as e:
            logger.error(f"跳转搜索页失败: {e}")
            yield event.plain_result(f"❌ 跳转搜索页失败: {str(e)}")

    @jm.command("pdf", aliases=["p"], priority=10)
    async def jm_pdf(
        self, event: AstrMessageEvent, album_id: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """发送本地漫画 PDF"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            album_id = album_id.strip()
            if not album_id.isdigit():
                yield event.plain_result("❌ 漫画ID必须是数字")
                return

            if not self._is_downloaded_album(album_id):
                yield event.plain_result(
                    f"❌ 本地未找到漫画 {album_id}，请先使用 /jm download {album_id} 下载"
                )
                return

            yield event.plain_result(f"⏳ 正在准备漫画 {album_id} 的 PDF...")

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, self._prepare_local_pdf_result, album_id
            )

            yield event.plain_result(
                self._build_pdf_success_message(
                    result["title"],
                    result.get("pdf_generated", False),
                )
            )
            yield self._send_pdf_result(event, result["pdf_path"])

            pdf_password = result.get("pdf_password")
            if pdf_password:
                yield event.plain_result(
                    self._build_pdf_password_message(pdf_password)
                )

        except Exception as e:
            logger.error(f"PDF发送失败: {e}")
            yield event.plain_result(f"❌ PDF 发送失败: {str(e)}")

    @jm.command("pdf-re", aliases=["pr"], priority=10)
    async def jm_pdf_re(
        self, event: AstrMessageEvent, album_id: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """强制重新生成并发送本地漫画 PDF"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            album_id = album_id.strip()
            if not album_id.isdigit():
                yield event.plain_result("❌ 漫画ID必须是数字")
                return

            if not self._is_downloaded_album(album_id):
                yield event.plain_result(
                    f"❌ 本地未找到漫画 {album_id}，请先使用 /jm download {album_id} 下载"
                )
                return

            yield event.plain_result(f"⏳ 正在强制重新生成漫画 {album_id} 的 PDF...")

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, self._prepare_local_pdf_result, album_id, True
            )

            yield event.plain_result(
                self._build_pdf_success_message(
                    result["title"],
                    result.get("pdf_generated", False),
                )
            )
            yield self._send_pdf_result(event, result["pdf_path"])

            pdf_password = result.get("pdf_password")
            if pdf_password:
                yield event.plain_result(
                    self._build_pdf_password_message(pdf_password)
                )

        except Exception as e:
            logger.error(f"强制重新生成PDF失败: {e}")
            yield event.plain_result(f"❌ PDF 发送失败: {str(e)}")

    @jm.command("info", aliases=["i"], priority=10)
    async def jm_info(
        self, event: AstrMessageEvent, album_id: str
    ) -> AsyncGenerator[MessageEventResult, None]:
        """获取漫画详情"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            client = self._get_client()
            if client is None:
                yield event.plain_result("❌ JMComic客户端初始化失败")
                return

            # 异步获取
            loop = asyncio.get_event_loop()
            info = await loop.run_in_executor(
                None, self._sync_get_info, album_id
            )

            if info is None:
                yield event.plain_result(f"❌ 未找到漫画 {album_id}")
                return

            text = f"""📖 漫画详情

📌 标题: {info['title']}
👤 作者: {info['author']}
📝 章节数: {info['chapter_count']}
🏷️ 标签: {info['tags']}
📄 简介: {info['description'][:200]}...

💡 使用 /jm download {album_id} 下载此漫画"""
            yield event.plain_result(text)

        except Exception as e:
            logger.error(f"获取详情失败: {e}")
            yield event.plain_result(f"❌ 获取详情失败: {str(e)}")

    @jm.command("list", aliases=["ls"], priority=10)
    async def jm_list(
        self, event: AstrMessageEvent
    ) -> AsyncGenerator[MessageEventResult, None]:
        """查看已下载列表"""
        try:
            if not self._is_jm_chat_allowed(event):
                yield event.plain_result("❌ 当前会话未被允许使用 JMComic 插件功能")
                return

            downloads = []
            for item in self.downloads_dir.iterdir():
                if item.is_dir():
                    info_file = item / "info.json"
                    if info_file.exists():
                        with open(info_file, "r", encoding="utf-8") as f:
                            info = json.load(f)
                            downloads.append(info)
                    else:
                        downloads.append(
                            {
                                "id": item.name,
                                "title": "未知标题",
                                "author": "未知作者",
                            }
                        )

            if not downloads:
                yield event.plain_result(
                    "📭 还没有下载任何漫画\n\n使用 /jm download <id> 下载漫画"
                )
                return

            text = f"📚 已下载漫画列表 ({len(downloads)}部):\n\n"
            for i, item in enumerate(downloads, 1):
                text += f"{i}. {item.get('title', '未知')}\n"
                text += f"   ID: {item.get('id', '未知')} | 作者: {item.get('author', '未知')}\n\n"

            yield event.plain_result(text)

        except Exception as e:
            logger.error(f"列出下载失败: {e}")
            yield event.plain_result(f"❌ 获取列表失败: {str(e)}")

    # ==================== 内部方法 ====================

    def _sync_download(
        self,
        album_id: str,
        force_redownload: bool = False,
    ) -> dict:
        """同步下载漫画"""
        try:
            if not force_redownload and self._is_downloaded_album(album_id):
                return self._prepare_local_pdf_result(album_id)

            import jmcomic

            option = self._get_option()
            if option is None:
                return {
                    "success": False,
                    "error": "JMComic配置初始化失败，请检查依赖和日志",
                }

            # 下载目录
            save_dir = self._get_album_dir(album_id)
            save_dir.mkdir(parents=True, exist_ok=True)

            # 显式指定下载路径，避免与插件目录结构不一致
            option.dir_rule.base_dir = str(save_dir)

            # 执行下载
            jmcomic.download_album(album_id, option)

            # 获取漫画信息（复用详情接口以确保数据完整性，避免 download 返回的对象缺失元数据）
            # 注意：这里会产生一次额外的 API 请求，但稳定性最高
            full_info = self._sync_get_info(album_id)
            if not full_info:
                raise RuntimeError("下载后获取漫画详情失败")

            # 保存信息文件
            info = {
                "id": album_id,
                "title": full_info.get("title", "未知标题"),
                "author": full_info.get("author", "未知作者"),
                "chapter_count": full_info.get("chapter_count", 0),
                "tags": full_info.get("tags", "无"),
                "description": full_info.get("description", "无简介"),
                # 动态数据可能在 info 中不存在，尝试从原 album 对象补救，或者默认为 0
                "page_count": full_info.get("page_count", 0),
                "likes": 0,
                "views": 0,
                "pub_date": "未知日期",
            }

            with open(save_dir / "info.json", "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)

            # 调用统一的 PDF 准备逻辑，它会从 info.json 中加载上述所有信息
            if self._is_auto_send_pdf_enabled():
                try:
                    return self._prepare_local_pdf_result(
                        album_id,
                        force_regenerate_pdf=force_redownload,
                    )
                except Exception as pdf_error:
                    logger.error(f"PDF生成异常: {pdf_error}")
                    # 即使 PDF 失败，也尽量返回完整元数据
                    return {
                        "success": True,
                        "id": album_id,
                        "title": info["title"],
                        "author": info["author"],
                        "chapter_count": info["chapter_count"],
                        "page_count": info["page_count"],
                        "tags": info["tags"],
                        "description": info["description"],
                        "likes": info["likes"],
                        "views": info["views"],
                        "pub_date": info["pub_date"],
                        "pdf_generated": False,
                        "pdf_sent": False,
                        "pdf_path": None,
                        "pdf_password": None,
                        "pdf_error": str(pdf_error),
                        "reused_local": False,
                    }
            else:
                # 不发送 PDF 时，也需要返回包含完整元数据的字典
                return {
                    "success": True,
                    "id": album_id,
                    "title": info["title"],
                    "author": info["author"],
                    "chapter_count": info["chapter_count"],
                    "page_count": info["page_count"],
                    "tags": info["tags"],
                    "description": info["description"],
                    "likes": info["likes"],
                    "views": info["views"],
                    "pub_date": info["pub_date"],
                    "pdf_generated": False,
                    "pdf_sent": False,
                    "pdf_path": None,
                    "pdf_password": None,
                    "pdf_error": None,
                    "reused_local": False,
                }
        except Exception as e:
            logger.error(f"下载异常: {e}")
            return {"success": False, "error": str(e)}

    async def _perform_search(self, event: AstrMessageEvent, keyword: str, page: int) -> str:
        """执行搜索并缓存当前会话的分页状态"""
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(
            None, self._sync_search, keyword, page
        )

        error_message = self._extract_search_error(results)
        if error_message is not None:
            return f"❌ {error_message}"

        items = results.get("items", [])
        page_count = int(results.get("page_count") or 0)
        if page_count and page > page_count:
            return f"❌ 页码超出范围，当前最多只有 {page_count} 页"

        if not items:
            if page > 1:
                return f'🔍 关键词 "{keyword}" 的第 {page} 页没有结果'
            return f'🔍 未找到与 "{keyword}" 相关的漫画'

        self._save_search_session(
            event,
            {
                "keyword": keyword,
                "page": results.get("page", page),
                "page_count": page_count,
                "total": results.get("total", 0),
                "page_size": self.SEARCH_PAGE_SIZE,
            },
        )
        return self._format_search_results(keyword, results)

    def _sync_search(self, keyword: str, page: int = 1) -> dict[str, Any]:
        """同步搜索漫画"""
        try:
            import jmcomic

            client = self._get_client()
            if client is None:
                raise RuntimeError("JMComic客户端初始化失败")

            display_page = max(page, 1)
            first_result = self._fetch_search_page(client, jmcomic, keyword, 1)
            first_content = self._extract_search_content(first_result)

            total = self._normalize_positive_int(
                getattr(first_result, "total", len(first_content))
            )
            source_page_count = self._normalize_positive_int(
                getattr(first_result, "page_count", 0)
            )
            source_page_size = self._normalize_positive_int(
                getattr(first_result, "page_size", len(first_content))
            ) or len(first_content)
            if source_page_size <= 0:
                source_page_size = self.SEARCH_PAGE_SIZE

            display_page_count = self._compute_display_page_count(total)
            if display_page_count and display_page > display_page_count:
                return {
                    "items": [],
                    "page": display_page,
                    "page_count": display_page_count,
                    "page_size": self.SEARCH_PAGE_SIZE,
                    "total": total,
                }

            start_index = (display_page - 1) * self.SEARCH_PAGE_SIZE
            source_page = (start_index // source_page_size) + 1
            offset = start_index % source_page_size

            result = first_result if source_page == 1 else self._fetch_search_page(
                client, jmcomic, keyword, source_page
            )

            content = self._extract_search_content(result)
            selected_items = list(content[offset : offset + self.SEARCH_PAGE_SIZE])

            if (
                len(selected_items) < self.SEARCH_PAGE_SIZE
                and source_page_count
                and source_page < source_page_count
            ):
                next_result = self._fetch_search_page(client, jmcomic, keyword, source_page + 1)
                next_content = self._extract_search_content(next_result)
                remaining = self.SEARCH_PAGE_SIZE - len(selected_items)
                selected_items.extend(next_content[:remaining])

            albums = []
            if selected_items:
                for item in selected_items:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        album_id = item[0]
                        album_info = item[1]
                    else:
                        album_id = getattr(item, "id", "未知")
                        album_info = item if isinstance(item, dict) else item

                    albums.append(
                        self._build_search_result_item(album_id, album_info)
                    )
            elif hasattr(first_result, "iter_id_title_tag") and display_page == 1:
                for index, (album_id, title, tags) in enumerate(first_result.iter_id_title_tag()):
                    if index >= self.SEARCH_PAGE_SIZE:
                        break
                    albums.append(
                        {
                            "id": str(album_id),
                            "title": self._normalize_title(title),
                            "author": "未知作者",
                            "tags": self._normalize_tags(tags),
                            "category": None,
                            "sub_category": None,
                            "pub_date": None,
                            "chapter_count": 0,
                            "page_count": 0,
                            "likes": 0,
                            "views": 0,
                        }
                    )
            elif hasattr(first_result, "iter_id_title") and display_page == 1:
                for index, (album_id, title) in enumerate(first_result.iter_id_title()):
                    if index >= self.SEARCH_PAGE_SIZE:
                        break
                    albums.append(
                        {
                            "id": str(album_id),
                            "title": self._normalize_title(title),
                            "author": "未知作者",
                            "tags": "无",
                            "category": None,
                            "sub_category": None,
                            "pub_date": None,
                            "chapter_count": 0,
                            "page_count": 0,
                            "likes": 0,
                            "views": 0,
                        }
                    )

            return {
                "items": albums,
                "page": display_page,
                "page_count": display_page_count,
                "page_size": self.SEARCH_PAGE_SIZE,
                "total": total,
            }
        except TypeError as e:
            logger.error(f"搜索参数不兼容: {e}")
            return {
                "error": "搜索接口与当前 jmcomic 版本不兼容，请检查依赖版本",
                "items": [],
                "page": max(page, 1),
            }
        except Exception as e:
            logger.error(f"搜索异常: {e}")
            return {
                "error": str(e),
                "items": [],
                "page": max(page, 1),
            }

    def _sync_get_info(self, album_id: str) -> dict[str, Any] | None:
        """同步获取漫画详情"""
        try:
            client = self._get_client()
            if client is None:
                raise RuntimeError("JMComic客户端初始化失败")

            album = client.get_album_detail(album_id)

            return {
                "id": album_id,
                "title": album.name if hasattr(album, "name") else "未知标题",
                "author": self._normalize_author(
                    album.author if hasattr(album, "author") else None
                ),
                "chapter_count": (
                    len(album.episode_list)
                    if hasattr(album, "episode_list")
                    else 0
                ),
                "tags": self._normalize_tags(
                    album.tags if hasattr(album, "tags") else None
                ),
                "description": self._normalize_description(
                    album.description if hasattr(album, "description") else None
                ),
                "page_count": (
                    album.page_count if hasattr(album, "page_count") else 0
                ),
                "likes": album.likes if hasattr(album, "likes") else 0,
                "views": album.views if hasattr(album, "views") else 0,
                "pub_date": (
                    str(album.pub_date)
                    if hasattr(album, "pub_date") and album.pub_date
                    else "未知日期"
                ),
            }
        except Exception as e:
            logger.error(f"获取详情异常: {e}")
            return None
