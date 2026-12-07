<p align="center">
  <img src="assets/banner.png" alt="中国文化短视频系统 · 作者：刘逸斌 · 版权所有 © 2026" width="100%">
</p>

<p align="center">
  <strong>作者：刘逸斌</strong> ｜ 版权所有 © 2026 刘逸斌 · All Rights Reserved
</p>

---

# 基于生成式 AI 的多语种中国文化短视频创作系统

**版本**: V3.0（镜头级动态视频） | **技术栈**: Python 3.12 + Flask + SQLite + ffmpeg | **作者**: 刘逸斌

输入一个中国文化主题，系统自动完成：

> 文化考据 → 结构化分镜 → 逐镜 TTS → 镜头级视频生成 → 字幕对齐 → 时间线合成 → 质量检查 → 多语种成片

成片由 **多个真实动态镜头片段** 剪辑而成，不是静态图片轮播；每个镜头带独立配音、字幕、转场，整体混入 BGM 并做响度归一与 ducking。默认 **6 镜 × 5 秒 ≈ 30 秒**，720P 生成、1080×1920 输出、24fps、9:16。

---

## 一、核心能力

| 能力 | 实现 |
|---|---|
| 文化准确性 | `knowledge/data/*.json` 策展知识（事实/来源/术语/禁忌/视觉母题）+ 规则事实核查；未命中主题强制人工复核 |
| 结构化分镜 | LLM 输出 JSON：镜头号、时长、画面、视频 Prompt、景别、运镜、转场、旁白、字幕、BGM/SFX、事实引用 |
| 真实动态镜头 | Agnes Video 2.5 Flash 纯文生视频（`mode=text`）；`MockVideoProvider` 零成本测试；失败重试，降级路径显式标记 |
| 一致性 | 风格圣经 + 固定 seed 贯穿所有镜头；可选上一镜尾帧衔接（`chain_last_frame`，需公网资源发布）；不再调用文生图 |
| 管理监控 | `/api/admin/jobs`、`/api/admin/costs`、`/api/admin/providers`；后台「镜头任务监控」展示降级、QC、成本与 Provider 健康 |
| 配音与对齐 | edge-tts 逐镜合成，词级时间戳；gTTS/静音兜底并标记 |
| 剪辑合成 | ffmpeg 三遍：归一化 → xfade 转场 → 混音/字幕/faststart；配音按镜头起点 `adelay`；时长不足只告警，不冻结末帧凑时长 |
| BGM | 程序五声音阶垫乐或本地 CC0 曲库，sidechain ducking + loudnorm |
| 任务队列 | SQLite WAL + 后台 worker + 心跳/恢复 + 断线 SSE 续传 + 单镜重试；重启后优先轮询已提交的 Provider 任务，避免重复扣费 |
| 质量检查 | 容器/规格/faststart、freezedetect、blackdetect、响度、音画同步、字幕覆盖、降级比例、provenance/license 完整性 |
| 成本控制 | 镜头数/时长/预算上限、并发 3、内容寻址缓存、预算台账、Provider 重试矩阵 |
| 版权合规 | 生成资产 provenance、BGM license、AI 披露、禁止抓取外部素材 |

---

## 二、快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

ffmpeg 通过 `imageio-ffmpeg` 自带二进制发现；如使用系统 ffmpeg，可设置 `FFMPEG_BINARY` / `FFPROBE_BINARY`。

### 2. 配置环境变量

复制 `.env.example` 为 `.env`，至少填写：

```ini
DEEPSEEK_API_KEY=sk-...
AGNES_API_KEY=...
SECRET_KEY=请替换为随机字符串
```

> 旧版 `config.py` 中曾硬编码的密钥必须轮换。代码优先读取环境变量，未设置时才回退到旧配置。

### 3. 启动 Web

```bash
python main.py
```

浏览器打开 http://127.0.0.1:5000 ，注册/登录后输入主题。页面提供：

- 6 步进度：文化考据 / 脚本分镜 / 配音对齐 / 镜头生成 / 时间线合成 / 智能质检
- 镜头网格：逐镜状态、尝试次数、缓存命中、降级标记、失败重试
- 高级参数：语种、镜头数、单镜时长、预算、一致性模式、Provider、BGM、字幕、水印
- 取消任务、断线重连、刷新后恢复最近任务
- 成片预览/下载、自动注册审核、我的视频与创作广场
- 管理后台「镜头任务监控」：逐镜状态、降级原因、QC、成本、Provider 健康

### 4. 命令行

```bash
# 只生成文化知识 + 分镜（不调用视频模型）
python main.py --cli 中国茶文化 --plan-only

# 零成本端到端（Mock Provider 生成动态测试片段）
python main.py --cli 中国茶文化 --langs zh --shots 6 --dry-run --no-web

# 真实视频生成（中文 2 镜小样）
python main.py --cli 中国茶文化 --langs zh --shots 2 --no-web

# 常用参数
python main.py --cli 汉服 --langs zh,en --shots 6 --seconds 5 \
  --budget 3 --consistency text --no-degrade --strict-qc
```

---

## 三、架构

```
Web UI（6 步进度 + 镜头网格）
        │ POST /api/jobs → {job_id}
        │ GET /api/jobs/{id}/events（SSE，按 seq 续传）
        ▼
Flask（认证/配额/敏感词/任务 API/审核入库）
        ▼
JobManager（SQLite WAL 队列、worker、心跳、恢复、取消/续跑）
        ▼
Pipeline
  1 CultureKnowledge.retrieve       knowledge.json
  2 StoryboardGenerator（LLM JSON） storyboard.json
  3 FactChecker                      fact_check
  4 逐镜 TTS + 时长锁定               audio/<lang>/
  5 ShotVideoGenerator               shots/<shot>.mp4
     ├ AgnesVideoProvider（mode=text）
     ├ MockVideoProvider
     └ 可选 chain_last_frame：上一镜尾帧作为下一镜首帧
  6 Aligner                          subtitles/<lang>.srt|ass
  7 TimelineBuilder                  timeline/<lang>.timeline.json
  8 FFmpegComposer                   render/<lang>.final.mp4
  9 QualityChecker                   qc/qc.json
 10 Provenance / Manifest            provenance.json / manifest.json
        ▼
SQLite: web/jobs.db（jobs / shot_jobs / job_events / job_costs / qc_reports / workers）
        ▼
output/{主题}_{语种}_{任务后缀}.mp4 + 缩略图
```

### 任务目录

```text
res/jobs/{job_id}/
  knowledge.json  storyboard.json
  shots/s01.mp4   s01.provider.json  s01.thumb.jpg  s01.last.png
  audio/zh/s01.mp3  s01.words.json   durations.json
  subtitles/zh.srt  zh.ass
  timeline/zh.timeline.json
  render/zh.final.mp4  zh.video.graph.txt  zh.thumb.jpg
  qc/qc.json
  manifest.json  provenance.json
```

缓存使用内容寻址：`cache/videos/{sha256}.mp4`，键包含 provider/model/模式/prompt/negative/时长/尺寸/画幅/seed/参考素材哈希/风格版本。

### 一致性策略

| `CONSISTENCY_MODE` | 行为 | 依赖 |
|---|---|---|
| `text`（默认） | 所有镜头直接文生视频，风格圣经 + 固定 seed 保持一致 | 无图片依赖 |
| `chain_last_frame` | 串行生成，抽取上一镜尾帧作为下一镜首帧 | 需 `ASSET_PUBLISH_MODE=local_http` + `PUBLIC_BASE_URL` |

项目不再调用文生图接口，也不生成风格参考图或关键帧图片。视频 API 的 `keyframe` / `reference` 能力仍保留在 Provider 层，供后续按需扩展；默认流水线只使用 `mode=text`。

---

## 四、API

| 路由 | 说明 |
|---|---|
| `POST /api/jobs` | 创建任务，`202 {job_id, estimated_cost_usd}` |
| `GET /api/jobs` | 当前用户任务列表（`status`/`limit`/`offset`） |
| `GET /api/jobs/{id}` | 状态、阶段、镜头、成本、QC、成片 |
| `GET /api/jobs/{id}/events?after_seq=N` | SSE 事件；断线用 seq 续传，终态发送 `job` 后关闭 |
| `POST /api/jobs/{id}/retry` | `{shot_indices?: [2,3]}`；不传则重试失败/降级镜头，成功镜头复用 |
| `POST /api/jobs/{id}/cancel` | 请求取消当前任务 |
| `GET /api/jobs/{id}/storyboard` | 分镜 JSON |
| `GET /api/jobs/{id}/artifacts` | 分镜/知识/QC/manifest/provenance |
| `GET /api/public/assets/{token}/{path}` | HMAC 签名 + TTL 的本地资源（仅供可选 `chain_last_frame` 抽帧使用，无需登录） |
| `GET /api/admin/jobs` | 管理员任务监控（状态、镜头、降级、QC、成本） |
| `GET /api/admin/costs` | 管理员成本概览（Provider / 按天 / Top 任务） |
| `GET /api/admin/providers` | 管理员 Provider 健康与能力 |
| `POST /api/generate` | 旧前端兼容 SSE；内部同样创建后台 Job |
| `GET /api/video/{filename}` | 成片播放（本人/管理员/已公开） |

SSE 事件：`stage`、`tts`、`shot`、`shots_done`、`timeline`、`compose`、`qc`、`publish`、`done`、`error`、`cancelled`、`finished`、`job`。

---

## 五、验收

```bash
# 1) 全量单测（Mock Provider，无外部 API 成本）
python -m pytest -q

# 2) 零成本端到端
python main.py --cli 中国茶文化 --langs zh --shots 6 --dry-run --no-web

# 3) 规格/流
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,r_frame_rate \
  -show_entries format=duration -of json output/中国茶文化_zh_*.mp4

# 4) 静态画面检查（应无冻结，或 only degraded）
ffmpeg -hide_banner -i output/中国茶文化_zh_*.mp4 \
  -vf freezedetect=n=0.003:d=0.5 -an -f null -

# 5) 响度
ffmpeg -hide_banner -i output/中国茶文化_zh_*.mp4 \
  -af loudnorm=print_format=summary -f null -
```

> `ffmpeg/ffprobe` 不在 PATH 时，可用项目依赖自带的二进制：
> `python -c "from modules.editing.ffmpeg_utils import find_ffmpeg; print(find_ffmpeg())"`，
> 再用该路径替换上面的 `ffmpeg`。

验收标准：

- [x] 成片由多个动态镜头片段剪辑而成，`timeline/*.json.video_track` 指向 `shots/*.mp4`
- [x] 每个镜头有真实/生成式动态；`freezedetect` 无非降级镜头 >1s 冻结
- [x] 不是静态图片轮播
- [x] 有配音、字幕、BGM；ASS/SRT 落盘，BGM provenance 可追溯
- [x] 音画同步：配音起点 = 镜头起点，QC 偏差阈值 100ms
- [x] xfade 转场，无黑帧；默认 6×5≈30s，镜头数不足下限时告警而不冻结凑时长
- [x] 失败镜头可单体重试或降级，`degraded` 写入 DB/QC/UI
- [x] 默认 6 镜 × 5s、1080×1920、24fps；可在 UI/配置修改
- [x] 任务队列、断线重连、服务重启恢复
- [x] 文化事实引用、禁忌 Prompt、provenance/license 输出

---

## 六、成本与限制

- Agnes Video 2.5 Flash：`720P`、`9:16`、`seconds` 4–12、`n=1`；刊例价 $0.025/秒，当前体验价以控制台为准。
- 默认 6×5s=30s ≈ $0.75；含重试上限约 $1.5–2.0。
- 单任务：镜头 3–8、单镜 4–12s、总视频秒数 ≤60、预算 ≤$3（可配置）。
- 全局/用户日预算、`VIDEO_GENERATION_ENABLED` kill switch、缓存与降级比例阈值均已接入。
- 降级比例超过 `MAX_DEGRADED_RATIO` 时任务失败，不输出“伪动态”成片。

---

## 七、目录

```text
core/            数据模型、错误分类
knowledge/       策展文化知识 JSON 与许可说明
modules/
  culture/       知识检索、事实核查
  script/        分镜 Prompt、生成、校验
  video/         Provider 适配、缓存、逐镜生成、降级
  audio/         逐镜 TTS、字幕对齐、BGM
  editing/       ffmpeg 工具、时间线、三遍合成
  qc/            质量检查
jobs/            SQLite 队列、worker、Pipeline、恢复、预算
web/             Flask 应用、任务 API、用户/管理后台、前端
tests/           Phase 0–5 单元/集成测试
output/          成片与缩略图
res/jobs/        任务隔离产物
```

---

## 八、安全与合规

- API Key 只放环境变量；`.env` 不入库；历史硬编码 Key 必须轮换。
- 视频/缩略图路由校验归属；仅本人、管理员或已公开视频可访问。
- 任务 ID/子目录使用 ASCII；ffmpeg 使用参数列表 + `filter_complex_script` + 相对路径，禁止 `shell=True`。
- 不抓取网络图片/视频/音乐；默认纯文生视频，不引入外部参考图。
- 字体随项目分发 OFL 授权的 Noto Sans SC（`assets/fonts/NotoSansSC-Regular.otf` + `OFL.txt`），缺失时才回退系统字体；BGM 必须带 `LICENSES.json` 或使用程序生成。
- 生成内容带 AI 披露与 `provenance.json`；`needs_review/degraded` 在后台高亮。

---

<div align="center">

**基于生成式 AI 的多语种中国文化短视频创作系统**

作者：刘逸斌 · 版权所有 © 2026 刘逸斌 · All Rights Reserved

<sub>本仓库代码、文档与生成资产版权归刘逸斌所有，未经书面许可不得复制、修改或再分发。</sub>

</div>
