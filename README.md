# JMComic AstrBot 插件

AstrBot 的 JMComic 漫画插件，基于 [JMComic-Crawler-Python](https://github.com/hect0x7/JMComic-Crawler-Python) 开发，提供分页搜索、详情查询、下载、PDF 发送与基础访问控制能力。

## 功能特性

- 🔍 **分页搜索**：支持关键词搜索、页码跳转、上一页 / 下一页翻页
- 🧾 **更丰富的搜索结果**：展示 ID、作者、标签、分类、页数、点赞、浏览、日期等信息
- 📥 **漫画下载**：通过 JM ID 下载整部漫画
- 📄 **PDF 发送**：下载后自动生成并发送 PDF，也支持对本地内容单独生成 / 重发
- 🔐 **PDF 加密**：可选为新生成 PDF 添加随机密码
- 👮 **访问控制**：支持会话白名单，AstrBot 管理员始终自动放行
- 🧠 **元数据补全**：会自动补全旧缓存中的下载元数据，避免提示消息字段缺失

## 命令列表

| 命令 | 说明 | 示例 |
|------|------|------|
| `/jm help` | 显示帮助信息 | `/jm help` |
| `/jm search <keyword>` | 搜索漫画 | `/jm search 催眠` |
| `/jm search <keyword> --page N` | 指定页搜索 | `/jm search 催眠 --page 2` |
| `/jm search-next` | 查看下一页搜索结果 | `/jm search-next` |
| `/jm search-prev` | 查看上一页搜索结果 | `/jm search-prev` |
| `/jm search-page <页码>` | 跳转到指定搜索页 | `/jm search-page 3` |
| `/jm info <id>` | 查看漫画详情 | `/jm info 12345` |
| `/jm download <id>` | 下载漫画并自动尝试发送 PDF | `/jm download 12345` |
| `/jm download-re <id>` | 强制重新下载漫画并按当前配置处理 PDF | `/jm download-re 12345` |
| `/jm pdf <id>` | 发送本地已下载漫画的 PDF | `/jm pdf 12345` |
| `/jm pdf-re <id>` | 强制重新生成本地漫画 PDF 并发送 | `/jm pdf-re 12345` |
| `/jm list` | 查看已下载列表 | `/jm list` |

### 命令别名

- `/jm dl` = `/jm download`
- `/jm dlr` = `/jm download-re`
- `/jm p` = `/jm pdf`
- `/jm pr` = `/jm pdf-re`
- `/jm s` = `/jm search`
- `/jm sp` = `/jm search-page`
- `/jm i` = `/jm info`
- `/jm ls` = `/jm list`

## 安装方法

1. 将 `astrbot_plugin_jmcomic` 文件夹放入 AstrBot 的 `data/plugins/` 目录
2. 在 AstrBot WebUI 中重新加载插件，或重启 AstrBot

## 依赖安装

AstrBot 首次加载插件时通常会自动安装依赖；如果自动安装失败，可手动执行：

```bash
pip install jmcomic>=2.7.0 aiohttp>=3.8.0 pyyaml>=6.0 img2pdf>=0.5.1 Pillow>=10.0.0 pypdf>=4.0.0
```

说明：

- `img2pdf` 是优先使用的 PDF 合并依赖
- 若环境中缺少 `img2pdf`，插件会退回到 Pillow(PIL) 方式生成 PDF
- `/jm search` 依赖运行环境中的 `jmcomic` 版本；不同版本的 `search` 方法签名可能略有差异

## 插件配置

AstrBot WebUI 会读取 `_conf_schema.json`。常用配置如下：

```yaml
proxy_enabled: true
proxy_url: "http://127.0.0.1:7897"
http_proxy: ""
https_proxy: ""

auto_send_pdf: true
pdf_compress_images: false
pdf_image_quality: "85"
pdf_encrypt_enabled: false

jm_target_whitelist: []

download_msg_show_id: true
download_msg_show_author: true
download_msg_show_chapter_count: true
download_msg_show_page_count: true
download_msg_show_likes: true
download_msg_show_views: true
download_msg_show_pub_date: true
download_msg_show_tags: true
download_msg_show_description: true
download_msg_tag_limit: 5
download_msg_description_limit: 120
```

配置说明：

- `proxy_enabled`：是否启用代理，默认开启
- `proxy_url`：统一代理地址，默认 `http://127.0.0.1:7897`
- `jm_target_whitelist`：允许使用 `/jm` 的群号、用户 ID 或完整会话标识列表；留空则不限制
- `download_msg_show_*`：控制下载成功消息中显示哪些元数据
- `download_msg_tag_limit`：标签显示上限；`0` 表示不限制
- `download_msg_description_limit`：简介最大字数；`0` 表示不截断

## PDF 行为说明

- 插件只使用自身的本地图片合并流程生成 PDF，不依赖 jmcomic 原生 PDF 导出
- `/jm download <id>`：
  - 本地未下载时先下载，再尝试生成并发送 PDF
  - 本地已存在时直接复用本地文件，并自动补全旧缓存元数据
- `/jm download-re <id>`：强制重新下载，并按当前配置处理 PDF
- `/jm pdf <id>`：只基于本地已下载内容发送 PDF
- `/jm pdf-re <id>`：无视已有 PDF，强制重新生成后发送
- 启用 `pdf_encrypt_enabled` 后，新生成或重新生成的 PDF 会附带随机密码，并单独回发密码提示

## 访问控制说明

- AstrBot 管理员（`admins_id`）始终自动放行
- 普通会话受 `jm_target_whitelist` 限制
- 白名单同时支持：
  - 群号
  - 用户 ID
  - `unified_msg_origin` 完整会话标识

## 数据存储

插件运行时下载内容会写入 AstrBot 的插件数据目录，例如：

```text
data/plugin_data/astrbot_plugin_jmcomic/downloads/
```

每个漫画目录通常包含：

- `info.json`：漫画元数据缓存
- 图片文件
- 生成的 PDF（若存在）

这些运行时文件不建议纳入版本控制。

## 注意事项

1. 该插件通常依赖代理访问 JMComic，默认统一代理地址为 `http://127.0.0.1:7897`
2. 漫画文件和导出的 PDF 可能占用较大存储空间
3. 搜索结果、详情页与下载元数据是否完整，取决于当前 `jmcomic` 版本和目标站点返回字段
4. 下载完成消息不会在群里回显本地绝对路径
5. 标签与简介可能包含 NSFW 内容，请根据自己的使用场景配置显示开关

## 致谢

- [JMComic-Crawler-Python](https://github.com/hect0x7/JMComic-Crawler-Python)
- [AstrBot](https://github.com/AstrBotDevs/AstrBot)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## License

本项目采用 [MIT License](./LICENSE)。
