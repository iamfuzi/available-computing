# 更新日志 (Changelog)

所有值得注意的项目更改都将记录在此文件中。

## [未发布]

## [v0.3.0] - 2026-12-29

### 2026-12-29 稳定性加固、告警降噪、`mpkb-translator` 接入与候选池裁定

**P0/P1 根治**
- 6 个适配器（`openrouter`、`declarative`、`groq`、`zhipu`、`agnes`、`siliconflow`）的 `health_check` 显式将非 401/402/403/404/429 的 HTTP 4xx 判为 `down / bad_request`，不再落入 `5xx` 兜底被标成 `slow / server_error`
- `services/health.py` 的 `active_probe`：`_PROBE_HTTP_STATUS` 补 `"bad_request": 400`；禁止失败探测把 `unknown`/`down` 模型提升进 `slow` 池或用快速失败耗时覆盖 `last_response_ms`；探测成功时清零 `consecutive_errors`
- `api/proxy.py`：已知非 chat 能力模型（如 `BAAI/bge-m3`）短时 `down`/冷却时不再直接返回误导性的 `404 model_not_found`，改为自动兜底到同类别可用模型；若全部不可用则返回可重试 `503 all_candidates_unavailable`

**P1 路由配置**
- `profiles/hotspot-classifier.yaml`：`model_deny_patterns` 增加 `scaledown`（标准 chat 稳报 400）与 `spark-x2.5-4b`（讯飞在 15s per-try 超时下复现 15.08s 切断→连续降级 down→6h 复活死循环）
- 新增 `profiles/mpkb-translator.yaml`：面向 `mpkb` 个人知识库阅读器（单并发低频批处理），限定 `groq`/`siliconflow`/`zhipu`/`agnes` 4 渠道，排除 `glm-z1` 与高空正文率 `gpt-oss-20b`（近 7 天 7.2% `empty_content`），`max_attempts=3` / `max_attempts_per_provider=1` / `deadline_ms=180000`（单次上游 60s）

**P2/P3 告警降噪、候选池裁定与测试文档**
- `services/event_recheck.py`：`policy_change` 告警收紧为仅在 `is_free is None`（如 402 → `billing_suspect` 需人工确认）时创建；429 复检仅静默更新 `free_type="quota"`，消除误报噪音
- 移除已 404 下架的候选源 `free_llm_api_resources`（`cheahjs/free-llm-api-resources`），`refresh_candidate_pool` 新增 `_retire_removed_sources()` 自动清理退场源状态并关闭告警
- 裁定 6 个待审候选厂商（`axforge` 需绑卡、`cl-d`/`gonka-broker`/`inpherio`/`runcrate`/`vaaya` 均含固定日/周/月配额上限），写入 `_ADMISSION_OVERRIDES` 归入 `excluded`
- 修复 3 个因 FastAPI `HTTPBearer` 缺省状态码差异导致的 401/403 断言，新增 4xx 探活、状态机防护、`consecutive_errors` 清零、候选源退场、准入裁定、`bge-m3` 兜底/503、`policy_change` 降噪与 profile 单测
- `docs/05-deployment.md` §9.3 补充 mini 主机 cron 实际 `AC_BACKUP_DIR=/mnt/f/fred-claw-backup/ac` 及 `claw_backup.py` 滚动保留 3 份的说明

### 2026-11-04 智谱 flash 文本线"全 down"根因修复（hotspot-profile 排除慢思考模型）

**根因（healthrecord 实证，修正 10-22"上游质量坍塌"误诊）**：`hotspot-classifier` profile `deadline_ms=45000 / max_attempts=3` → 代理层 per-try 超时恰为 15s（proxy.py 按墙钟均分）；glm-4/4.5/4.7-flash 思考型真实补全需 15-30s（探测禁思考 2.4s 能过、真实流量过不了）→ 被动调用全部在 15033-15127ms 处被客户端切断（network_error、http_status=null）→ 连续 3 次被动降级 down → 6h 重探复活 → 接流量再被杀，循环一周+。视觉线（4.6v/4.7）另叠加真 429 循环（账户 RPM=5 被 hotspot 夜间视觉突发打满 + event_recheck 放大），属按设计 shed、维持现状

**修复（方案 d，用户确认）**：profile `model_deny_patterns` 增加 `glm-4-flash` / `glm-4.5-flash` / `glm-4.7-flash`——hotspot 45s 延迟预期不动，flash 文本线不再被 15s 杀手误杀（对无 deadline 的调用方仍可用）。`glm-4v-flash`（4-13s，15s 内完成）与 4.6v/4.1v-thinking 不受 pattern 影响，显式视觉调用照常。方案 a（deadline 45s→90s）待 hotspot 侧确认尾延迟预期后再上，届时可移除本组排除

**验证**：pattern 匹配单测语义核对（4v/4.6v/4.1v 不误伤）；全套 463 测试通过；生产部署后运行时验证

### 2026-10-22 账户型限流供应商适配（智谱实测限流模型落地）

**背景调研（官方文档 + 零余额账户实测）**：智谱限流是**按账户×模型的并发数**（非 RPM/TPM，1302=账户并发超限、1305=平台过载）；另有一层未公开的账户级突发风控——约 2 分钟内累计 ~10+ 次调用（~7 req/min 持续）即触发全 Key 临时封禁（1000 身份验证失败，~2 分钟自愈），间隔 20 秒（3/min）安全。既有 `provider_rpm:智谱=30` 是 09-30 把 1305 误当账户限制定的，远高于真实突发阈值；探测路径完全不受 provider_rpm 约束（重探间隔 2s，本身就是可触发封禁的突发——flash 线反复救不回的帮凶）

**新 Setting ×2（渠道级，覆盖该渠道全部模型）**
- `provider_concurrency:<channel_id>`：渠道级在途并发上限（槽位机制扩展——模型级信号量之外再套渠道级信号量，获取/释放按对象严格对称，限值热更改安全）；生产智谱=5
- `probe_interval_sec:<channel_id>`：渠道级探测间隔（心跳/发现基线/down 重探三条路径统一生效）；生产智谱=15s
- 生产调整：`provider_rpm:智谱` 30→5（3/min 实测安全 + 智谱免费层历史 5 RPM 口径）；智谱超限流量按设计 local shed 换道其他渠道

**验证**：+6 测试（渠道并发跨模型封顶/无 Setting 不受限/探测间隔三分支），全套 463 通过；生产部署后运行时验证

### 2026-10-03 冷却后模型蒸发修复（unknown 复验盲区）

**根因**：模型一次 429 进入冷却后，`recover_expired_cooldowns` 把到期模型翻成 `unknown`——路由排除该状态，而唯一会碰 unknown 的心跳探测只覆盖闲置 ≥7 天的模型（刚服务过流量的模型 anchor 新鲜，7 天内轮不到）。净效果：**一次 429 = 被踢出路由至少一周**。生产实证：Groq 三个免费模型 09-30 起在 unknown 沉睡三天（手动探测 1.2s 全部救回）、glm-4.5/4.7-flash 同路径；10-02→10-03 高峰期可路由池 44→25 的萎缩主要由此贡献

**修复（两处互补）**
- 冷却到期恢复目标从 `unknown` 改为 `slow`（可路由、降权）：429 是配额证据不是健康证据——模型被限流恰恰说明它在被用；下一个真实成功会重新排序，连续 429 的指数退避（≤15min）防热循环。从未验证过的模型（`last_verified_at` 为空）仍回 `unknown`，未验证模型不得凭 429 入池，交由重探任务验证
- 6h 周期重探任务（原 `reprobe_down_models`）选模范围从 `down` 扩为 `down + unknown`：unknown 是新入库未验证、事件复检异常与历史冷却遗留的落点，预算上限与最旧优先轮转对两者一视同仁；`active_probe` 的 4h 近期真实调用跳过同步豁免 `unknown`（否则近期被真实流量打过的 unknown 永远探测不到）

**验证**：新增 6 个测试（冷却三分支、4h 跳过正反例、重探覆盖 unknown/排除付费）；全套 457 通过

### 2026-10-02 高峰容量与路由质量批次

**数据库连接池**
- QueuePool 从默认 5+10 提至 `DB_POOL_SIZE=30` / `DB_MAX_OVERFLOW=60`（env 可配）+ SQLite busy timeout 15s——流量高峰（~150 req/min）与备份/清理任务重叠窗口出现 6 次连接池耗尽（30s 等待后 500）

**限流预算**
- 新增 per-model RPM 覆写 Setting `model_rpm:<model_id>`（优先级：Setting → 观测头/白名单 → PROXY_DEFAULT_MODEL_RPM 地板）。动机：硅基 embeddings/rerank 不发限流头，30 RPM 地板把热点重排高峰 shed 掉 16%（26 分钟 440 次 local_model_budget_exceeded）
- `deploy-host.sh` 显式 `PROXY_API_KEY_RATE_LIMIT=300`（默认 120 在高峰不够用）
- 生产 Setting：`model_rpm:BAAI/bge-reranker-v2-m3=300`、`model_rpm:BAAI/bge-m3=300`、`provider_rpm:硅基=600`

**路由评分**
- `route_score_key` 延迟信号改用近期**真实流量（passive）成功记录的中位数**，无被动历史才回退 `last_response_ms`（探测值）。动机：探测小 payload 延迟覆盖点值后，每次探测扫尾 auto:text 都偏向刚验证的重型模型（550B 模型 12s 答 5 字问题）；探测记录不再污染排序
- 成功率与延迟合并为一次查询（`recent_traffic_evidence`），原 `recent_success_rate` 保留兼容

### 2026-09-30 生产诊断与修复批次

**探测体系（三份适配器同款误杀修复）**
- OpenRouter/智谱/Groq 探测 `max_tokens=20` 使 reasoning 型免费模型 content 恒空 → 误判 empty_response；预算提至 200 且思考字段非空即视为存活（`reasoning` / `reasoning_content`）。智谱 4.5+ 系探测附带 `thinking:{type:disabled}`（探测延迟 28s→5s），探测超时默认 10s→30s 且 env 可配
- 401/403 一律归 auth_failed 导致渠道被误标 key_invalid（实为地区/客户端类型限制）→ 按错误体分类 `access_restricted`；渠道级失效须 validate_key 复核；恢复自动关闭告警
- 429 区分平台配额（error_type）与上游过载（provider_code）；流式 SSE 中途错误事件（`error`/`finish_reason:"error"`）计入健康并走 429 冷却；解析裸 `X-RateLimit-*` 头；Groq limit-requests 头单位为 RPD

**限流与探活**
- 新增 per-channel 探测日预算 `probe_daily_budget:<id>`（心跳/发现基线/down 重探共用，manual 不受限）
- 新增渠道级 TPM 防护 `provider_tpm:<id>`：非流式按 usage 精确计量、流式按 SSE 字节估算，超限本地换道
- 全渠道 RPM/探活预算按官方文档+实测校准（OR 15/6、Groq 60、智谱 30/10、硅基 300、Kilo 3/20、Agnes 10、讯飞 30）
- `flush_usage` 加 misfire 宽限，消除每分钟的调度告警噪音

**渠道接入**
- Groq 渠道上线（经主机 v2ray 代理出海，容器 HTTP(S)_PROXY + NO_PROXY 直连白名单）；白名单显式三条 gpt-oss-120b/20b、qwen3.8-27b；音频端点与安全分类器（guard 新类别）不入聊天池
- 智谱免费线对齐官方文档：新增 glm-4.5-flash（目录不返回、靠白名单入池）；glm-z1-flash 官方已不列、实测可用保留观察

**可观测性与运维**
- 新增请求级日志表 RequestLog（7 天保留）+ `GET /api/v1/pool/request-logs` 查询端点；错误路径经 `_make_ac_error` 单点埋记
- `/v1/models` 跨渠道去重（同 `:free` slug 双渠道只列最优可路由副本）
- `scripts/deploy-host.sh` 固化生产容器全部配置（含代理）+ docker 日志轮转；`backup.sh`/`check-backup.sh` 改用 python3（无 sqlite3 CLI 依赖）并输出 `~/ac-backups`
- 6 个真死模型人工裁定出池（lyria 地区锁、inkling 客户端门槛）

### 新增 (Added)
- **候选厂商详细视图功能** - 候选厂商页面新增可点击统计卡片和详细筛选功能
  - 四种筛选类型：可继续审核、OpenAI 兼容候选、准入排除、抓取来源
  - 动态候选列表筛选和平滑滚动交互
  - 性能优化：使用 useMemo 缓存筛选结果
  - 完整的 TypeScript 类型支持和无障碍属性

### 改进 (Improved)
- 候选厂商管理页面用户体验优化
- 统计卡片可交互，支持点击筛选查看不同类型的候选厂商

### 技术细节 (Technical Details)
- 新增 `DetailView` 类型定义用于管理筛选状态
- 实现 `candidateCounts` 计算逻辑和 `visibleCandidates` 筛选逻辑  
- 添加 `showDetail` 函数处理交互和平滑滚动
- 使用 React Hooks 最佳实践：useMemo、useRef、useState

---

## 版本历史

### v0.1.0 (2026-07-31) - 候选厂商管理增强
- 重构候选厂商页面UI，新增详细视图和筛选功能
- 代码变更：+201/-59 行，主要在 `frontend/src/pages/Candidates.tsx`

### 早期版本
- Personal V1 基础功能实现（统一代理、调用日志、代理 Key 策略等）
- 三层健康监控和自动回退机制
- 候选池基础功能
