# 知识与素材许可政策

## 1. 知识库来源

`knowledge/data/*.json` 中的事实条目只记录**陈述摘要**与**来源链接**，不复制来源原文。
来源以 UNESCO、Encyclopaedia Britannica、The Metropolitan Museum of Art、
The British Museum、中国非物质文化遗产网等公开权威资料为主。

- `license` 字段为 `citation-only`：仅用于事实核查与引用，不作为素材再分发。
- 每条事实必须至少关联一个 `source_id`；无来源的条目不得进入分镜 Prompt。
- 知识库由人工策展并标注 `review_status`。未策展主题会强制标记 `needs_review=true`。

## 2. 生成素材

系统不抓取网络图片、视频或音乐。所有镜头视频、关键帧和参考图必须来自：

1. 本项目调用的生成式模型（记录 provider/model/prompt_hash/seed）；或
2. 用户自行提供并确认拥有使用权的素材；或
3. 项目内置、许可明确的可分发素材。

每项生成资产都会写入 `provenance.json`，记录来源类型、模型、Prompt 哈希、
seed、许可与生成时间。

## 3. BGM

- 默认使用程序生成的五声音阶垫乐（`source_type=procedural`），无第三方版权风险。
- 如使用本地曲库，必须在 `assets/bgm/LICENSES.json` 中登记标题、作者、
  许可证、来源 URL 与文件 SHA-256；缺失或校验失败的文件会被拒绝使用。

## 4. 字体

字幕优先使用随项目分发的 OFL 字体（如 Noto Sans SC）。不得把 Windows 系统字体
复制进项目再分发。找不到 OFL 字体时，系统只在本机运行时回退到系统字体，
并在 `provenance.json` 中标注 `system-fallback`。

## 5. 人工复核

以下情况必须在管理后台人工复核后才能发布到创作广场：

- 主题未命中策展知识库；
- 事实核查存在未支撑断言；
- 存在降级镜头（`degraded=true`）；
- QC 结果为 `warn`；
- 用户主动要求复核。

> 本文件是工程合规说明，不构成法律意见。正式商用前请由法务复核各来源的
> 使用条款与生成式 AI 平台的内容政策。
