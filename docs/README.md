# docs 文档地图（2026-09-18 整理）

> 新人/新 agent 入口。三栏：**权威文档**（干活依据）、**活跃参考**（有保留价值的在用品）、**已归档**（历史，别据此安排工作）。
> 变更规则：移动/归档任何文档后，必须回本文件同步。

## 一、权威文档（当前生效，干活依据）

| 文档 | 角色 | 备注 |
|---|---|---|
| `openapi.yaml` | **唯一契约真相源**（v1.28.0 · 87 paths · 120 operations · 205 schemas · 表 48 张 / 单 head `b4e9f6a3c1d2`） | 改动走 X0 评审；v1.7.0 = G 板块增量（用量/报错/违规/奖章/埋点），v1.7.1 = C 板块增量（考试/计时会话/记录回写/目标树），v1.8.0 = A 板块增量（邀请码注册 / 出生年份 / 提升体验开关 / 监护人确认结果页 / 群体参照授权前置），2026-09-30；v1.9.0 = PR #50/#51 增量（Chat 真链路 / 目标删除与归档完成时间 / 危机两层检测 / 计划单目标整段规则），2026-10-12；v1.10.0 = F 媒体存储（`POST /f/media` + `GET /f/media/{key}` + `MediaUploadResponse`），2026-10-18；v1.11.0 = F 媒体删除（`DELETE /f/media/{key}`，幂等 204 / 越权 403），2026-10-18；v1.12.0 = Chat 识图（`ChatMessageRequest.mediaKey` + 多模态 content；出域口径按 lead-1 判断执行、待 Skyer 追认），2026-10-18；v1.13.0 = 带图 Chat 异步化（`POST /chat/media` 入队 202 + `GET /chat/jobs/{jobId}` 轮询；**纯文本 `POST /chat` 同步路径一字未改**），2026-10-18；v1.14.0 = 文档漂移收口（`ChatMessageRequest.mediaKey` 标记废弃、带图统一走 `/chat/media`；补齐版本沿革与 `pilot 运营与治理` tag 声明），2026-10-22；v1.15.0 = 画像条目链路（PR #77：`/me/profile/{group}` 可见/可改/可删，Skyer 拍板）与 F 板块作业单抽取（dev-7）**双 PR 撞号**——合并时统一收进 v1.17.0，现行契约两者形状都在、description 现存条目记的是作业单侧，2026-11-01；v1.16.0 = E 板块收藏落地（`/me/collection` 4 path / 9 操作：D46 快照 / #41 虚化 / #52 覆盖），2026-11-01（PR #80）；v1.17.0 = 双 PR 并入 main 的版本协调（作业单整合），2026-11-02（PR #81）；v1.17.1 = E 收藏前端接线 + `CollectionItemCreateResult` + `sourceMap`（契约漂移修补，dev-8），2026-11-03（PR #83）；v1.18.0 = #47 摘要进收藏（`POST /f/media/{key}/summary`，privacy_filter 脱敏），2026-11-03（PR #86）；v1.19.0 = P0 时区修复契约口径补记（`APIModel` 基座：date-time 统一 UTC Z 后缀；无形状增删），2026-11-03（PR #87，本条为补记）；v1.19.1 = E 收藏域三处契约回退收口（I1 `POST /me/collection/items` 的 201 `$ref` 改回 `CollectionItemCreateResult`；I2 `CollectionHighlight` / `CollectionBlurState` 补 `required: [start, end]` 并纠正 start 描述里「直接取 selection 字符偏移」的 UTF-16/码点错误表述；I5 后端 `schemas/collection.py` 兑现 `CollectionSnapshot.sourceMap`，基座保持 `APIModel`、零数据库迁移），2026-11-06；v1.20.0 = 文档/契约一致性收口（新增 `/me/guardian-authorization` POST+DELETE——routes/user.py 既有端点首次入契约；修复 `/me/profile/{group}/{key}` delete 槽位被监护人撤销占用的错位；worksheet extract 补 503、collection items 补 404；sourceMap 去 nullable），2026-11-08；v1.21.0 = E 板块首页推荐卡立项（PR1 契约先行：新增 `GET /me/home-cards` 三组卡 + `POST /me/card-impressions` 事件上报；新增 schema `HomeCard` / `HomeCardGroupResult` / `CardImpressionCreate`，复用 `CardGroup` / `CardAction` / `CardImpression`——三者首次被 path 引用），2026-11-08；v1.22.0 = D 板块 L128 精品样例入库可检索（新增 `GET /explanations` + `ExplanationList`；**隐私边界口径入契约**：isCurated=true 公共跨用户可见 / isCurated=false 严格按用户隔离；顶层 tags 顺带补声明「收藏」——/me/collection 系 3 条 path 一直引用未声明；其余 5 条 search 端点仍未文档化留 N5），2026-11-11 ；v1.23.0 = N5 search 域 5 条端点入契约（`POST /search-archives` / `GET /search-archives` / `GET /search-archives/{archive_id}` / `POST /explanations` 双状态码 original=200·regenerated=201 / `GET /explanations/{explanation_id}`；新增 schema `KnowledgeRef`（知识引用协议四字段）/ `SearchArchiveCreate` / `SearchArchiveList` / `ExplanationCreate`；`SearchArchive.pointIds` items 改 `$ref KnowledgeRef` 并补 `solutions`/`solutionCount`），2026-11-13 ；v1.24.0 = B 板块结构化 refs 立项（PR1 契约先行：新增 schema `ChatStructuredPayload`——D22 意图层三键 refs/generated/instruction；`ChatMessageRequest` 与 `ChatMediaJobRequest` 各加可选 `structuredPayload`，均不进 required；三条口径=按 chip 分流无兼容层/实体引用不算用户内容/宽松不按 type oneOf），2026-11-15；v1.25.0 = F 板块带图出域口径对齐（A1，2026-11-27 Skyer 复核：`user_error_content` 正式覆盖 `/chat` 带图分支 / `/chat/media` / `/f/worksheet/extract` / `/f/media/{key}/summary`；新增可选请求头 `X-Egress-Confirm`，开关关时 428 `EGRESS_CONFIRM_REQUIRED` + 一次性确认；开启 `knowledgeAiEgressEnabled` 对未满 14 岁加监护人校验），2026-11-27 |
| `openapi-usage.md` | 契约使用说明 | 内含历史校验记录，以文首当前口径为准 |
| `product-redesign-target.md` | **产品目标态** v0.29（D1–D59） | 不含 UI 视觉细节 |
| `visual-language.md` | **视觉语言基准** v0.2（品牌世界观 / 色板 / 字体时态 / 蓝色两种存在 / 文案红线 / 落地页八屏 / 动效分层） | 2026-09-25 新建、2026-09-27 落地页实现后回写 As-built（§7 顶部）。**落地页已实现（feat/landing-page 分支）**；**产品内视觉仍属讨论阶段（#51 未拍板）** |
| `product-redesign-target.html` | 目标态汇报页 | Skyer 9/17 亲自重做的结构，**只增量编辑，禁止覆盖重建** |
| `refactor-development-plan.md` | 重构主计划（里程碑 M0–M6 / 依赖 / 验收门） | 实施方案四件套 ① |
| `refactor-module-contracts.md` | 板块契约（10 板块所有权 / 协议 / 文件独占表） | 四件套 ②，可当任务单发 |
| `refactor-migration-checklist.md` | 迁移清单（现有页面/接口/表逐项处置） | 四件套 ③ |
| `refactor-decision-mapping.md` | D1–D59 全量映射（零孤儿验收索引） | 四件套 ④ |
| `refactor-dispatch-cards.md` | 十板块派发卡（边界 / 依赖 / 验收 / 禁止项） | 2026-10-04 补登记（dev-3 巡检发现漏登记）。⚠️ **卡内事实可能滞后于代码**——卡 E 曾误写「services 下没有 communityApi.ts」而实际早已存在，用前先回查代码 |
| `pilot-crisis-review-template.md` | 危机响应评审模板 + 第 0 号实测记录 | 2026-10-04 补登记（dev-3 巡检发现漏登记）。红线「危机响应触发正确率 100%」的记录载体；召回缺口以 `xfail(strict)` 挂牌留痕 |
| `x2-e2e-real-run-2026-10-30.md` | **X2 发布验收 · E2E 实测记录**（注册→登录→Chat 真链路→拍题→计划→用量，六步真实响应/耗时/失败点） | 2026-10-30 新增（dev-3，派单 x2-acceptance）。销掉主计划 §5 第 3/4 项「未在浏览器真跑过」的欠账；抓出 1 个 P0（计时页白屏）与 1 个 P1（慢 LLM 调用辅助写丢失） |
| `x2-degradation-matrix-verified.md` | **X2 发布验收 · 降级矩阵实测记录**（13 行逐条真实触发，12 行有实测、1 行注明未测） | 2026-10-30 新增（dev-3）。主计划 §7 门 4「降级矩阵每条有实测记录」的第一份完整载体；mock/SMTP/重启对账/库不可用等口径全部实测坐实 |
| `x2-performance-budget.md` | **X2 发布验收 · 性能预算实测记录**（设计定义项逐条对照判定 + 无定义维度实测给数据、阈值待 Skyer） | 2026-11-01 新增（dev-3，派单 x2-perf）。X2 五类里最后一类；对照 landing-page-dev-spec §7 五项（主包/landing-gfx/路由 chunk/字体/LCP）+ API 十四端点 p50/p95/max + 10 线程并发 + 四页加载计时；§C 列 7 项预算空位待拍板 |
| `refactor-implementation-notes.md` | 执行细节（计量/上传/治理/稳定 ID 等） | 与目标态配套 |
| `landing-page-dev-spec.md` | **落地页开发实施文档**（技术基线 / 动效引入与实测回填 / 逐屏规格 / 素材与占位 / 降级矩阵 / 性能终版数字 / 验收走查） | 2026-09-25 新建、2026-09-27 实现完成并走查（1440×900 + 375×720）；**视觉与文案的真源是 `visual-language.md`，本文只写实现**。⚠️ 此行曾在本分支合并 main 时被冲突解决误删，2026-09-27 恢复 |
| `pilot-metrics-and-admission.md` | **pilot 核心指标 + pilot→beta 准入标准（#53）v1.0**（阈值已锁定） | 2026-09-25 v0.1 定口径 → **2026-10-02 阈值全部拍板升 v1.0**（次周留存降观察项、样本两期 20→50、5xx 监控列为一期必做）。⚠️ **§5 一期前置 6 项未销项前，§2 验收门无法判定**；决策记录见 `pilot-threshold-proposal.md` |
| `pilot-threshold-proposal.md` | #53 阈值建议稿（13 项建议值 + 样本量判定力分析 + 指标可读性前置清单） | 2026-10-02 新建、**同日全部拍板**。**已非基线**，保留作决策记录（记下哪些数被否与原因） |
| `five-xx-rate-sql.md` | **5xx 率查询 SQL**（SQLite 已实测 / Postgres-Neon 待实测）+ 口径说明 | 2026-10-03 新建。为 §2.2 验收门固化 SQL 文本——原先它只存在于 dev-2 本地分支的 commit b82d837 与 gitignore 的临时文件里，worktree 一删就丢。§5 第 6 项 Neon 验证的直接输入 |
| `refactor-2026-09-feature-ia-logic.md` | 现状基线（功能清单/IA/技术债） | 与勘误对照读 |
| `refactor-baseline-recheck-2026-09-18.md` | 现状勘误（10 条已过时 / 7 条仍准确 / 新发现） | 以 HEAD 实测为准 |
| `refactor-d-knowledge-ref-protocol.md` | **知识引用协议**（D 产出 → F/B/E 消费）：`{pointId, subjectCode, name, mastery?}` | 2026-09-29 新增、**2026-09-30 移入权威栏**；**文本已冻结**，消费方按此开发不必等实现，且**不得自行扩展字段** |
| `../PRD-学习状态智能助手.md` | 板块一/二需求基线 + 合规红线 §12 | 新形态以目标态为准（文首有定位说明） |

> v1.26.0 题本契约先行：题本受限问答用归属校验后的记录引用；新增讲解快照、可选整理状态、原图附件与拍照抽取定义。题本问答、讲解快照、拍照录入及原图附件已在隔离环境验收；PostgreSQL 迁移、真实模型、R2 和手机相机未验，本次不部署。

> v1.27.0 新增独立今日队列、主动加练、北京时间到期和评分幂等，已通过隔离验收。
>
> v1.28.0 定义主对话 2C 复习分流，复用确认卡与既有题本、导学入口，业务实现待交付。

## 二、活跃参考（在用品，非行动依据）

| 文档 | 角色 | 状态 |
|---|---|---|
| `deployment-stack-evaluation.md` | 部署栈选型 + 落地清单 | P0/P1/P2 多数已完成（文首状态说明）；剩平台选型/密钥/R2 |
| `pending-decisions.md` | #1–#53 决策痕迹 | 已批量拍板，仅支付三项推迟 |
| `module3-consent-copy.md` | 社区授权文案 v1.0（定稿） | 文案资产仍生效，重构 M4 社区接线时复用 |
| `ref-openmaic-harness-notes.md` | 外部调研：OpenMAIC / Pi Agent Harness 对 2.0「桌面端 + harness」的参考（#53） | 2026-09-22 新增，非契约、非行动依据 |
| `ref-openmaic-pedagogy-notes.md` | 外部调研：OpenMAIC 教学法 skills（红线清单 / 提问规范 / 理论锚点） | 2026-09-22 新增，非契约、非行动依据 |
| `desktop-timing-assessment.md` | 桌面端前移到 beta 的影响评估与建议（**决策前置材料，尚未拍板**） | 2026-09-22 新增，非契约、非行动依据 |
| `ref-ai-ide-landing-notes.md` | 外部调研：AI 编程工具落地页参考（Qoder/Trae/Antigravity——信任卖点 / 代际修辞 / 用户墙；落地页「信任屏」的依据） | 2026-09-25 新增，非契约、非行动依据 |
| `landing-conversation-samples.md` | 落地页真对话素材（S1–S5 跑批，GLM-5.3-Flash）+ Chat prompt 基线体检记录与三条修正发现 | 2026-09-25 新增；S6 危机转介按决定不跑；配图/文案可直接取用 |
| `docs-site-structure.md` | **公开文档站结构**（`/docs` 的 7 章 38 页骨架 / 页面模板 / status 三态规则 / 价格与计费措辞硬约束 / 致家长内容骨架） | 2026-09-29 新建。**团队内部文档不对外**——页面正文写在 `frontend/src/pages/Docs/content/`，与内部 `docs/` 严格分离 |
| `refactor-c-handoff-to-x0.md` | **C → X0 变更单**：`self_report` 软字段可空化 + 记录来源字段（D20/D34/D49） | 2026-09-25 新增；**已实现并验证，待 X0 评审合入** |
| `refactor-d-handoff-to-x0.md` | **D → X0 变更单** v2.0：搜题/讲解 paths 待登记、`pointIds` 改 `KnowledgeRef`、出域口径（新增 `user_error_content`）与难度覆写（方案 1 独立表）**已拍板** | 2026-09-29 新增、2026-09-30 按评审修订；题本/搜题/讲解均已实现并验证，剩契约登记类动作 |
| `error-book-v2-draft.md` | **错题本 v2 需求草案**（RDD-ERRBOOK-002）：录入 / 组织 / 分组与章节视图 / 全屏复习 / 对话接入的目标态素材 | 2026-11-27 由远端 `feature/wrong-question-bank` 分支的 spec 降为「草案／待评审」后收编；按 2026-11-26/27 决策修订（IA 并回知识页、E0–E6 改号、`stage` 闸门去掉、拍照录入改多模态、收藏转题本否决）。**非行动依据**，逐条拍板前不得派工；已拍板项见文末附录 C |

## 三、已归档（`archive/` · 历史留痕，勿据此安排工作）

| 文档 | 是什么 | 归档理由 |
|---|---|---|
| `archive/api-design-unified.md` | 早期统一 API 设计（板块一） | 已被 openapi.yaml 取代（母子关系反转） |
| `archive/backend-changes-plan-a.md` | 导学推荐后端改动说明 | 方案 A 已交付，自带头注 |
| `archive/module2-backlog.md` | 板块二剩余 backlog | 未完事项由 X2（QA）接管 |
| `archive/module2-next-iteration-tasks.md` | 板块二下一迭代任务 | 迭代已交付 |
| `archive/module2-refinement-plan.md` | 板块二完善计划 | 迭代已交付 |
| `archive/module2-3-development-plan.md` | 板块二/三开发计划书 | 历史快照，自带头注 |
| `archive/module2-3-gap-architecture-api-checklist.md` | 模块二/三缺口清单 | 缺口已闭合 |
| `archive/module2-3-as-built-vs-plan.md` | 计划 vs 实际交付对照 | 对照基线，事实留痕 |
| `archive/module3-development-plan.md` | 板块三开发计划 | M1–M5 已交付（`d0d3f54`） |
| `archive/module3-m0-decision-proposal.md` + `archive/module3-m0-decisions.html` | 板块三 M0 决策 v1.7 | M0 已关闭 |
| `archive/module3-privacy-review.md` | 板块三隐私预评审纪要 | 评审已完成并落实 |
| `archive/module3-statistics-view-design.md` | 统计视图层设计草案 | 已被实现 |
| `archive/mvp-fix-2026-08-18-postfix.md` | MVP 修复回归报告 | 一次性回归记录 |
| `archive/handoff-ui-redesign-2026-08-18.md` | 「人文风·空气感」UI 重设计交接 | 已被 v0.3 液态玻璃取代，且 UI 未最终拍板（#51） |
| `archive/next-ui-redesign-spec.md` | 下一版 UI 重设计规范 draft | 同上，待新视觉设计文档取代 |
| `archive/feature-placeholder-audit.md` + `archive/feature-placeholder-audit.html` | 空界面/假功能盘点（8-29） | 多项已修复，现状以 `refactor-baseline-recheck-2026-09-18.md` 为准 |
| `archive/adr-graph-visualization.md` | ADR：图谱选 vis-network | 决策仍生效，文档留痕 |
| `archive/adr-vector-embedding.md` | ADR：本地向量库与 embedding 选型 | 决策仍生效（错题本地向量化不出域），文档留痕 |
| `archive/slide-outline.md` | 8-19 对外路演 PPT 大纲 | 一次性产物 |

## 四、其他

- 归档文件内部的相互引用仍为同目录相对路径，移动后未断；活跃文档对归档文件的引用已全部改为 `archive/` 前缀（全量断链检查 0 残留，2026-09-18）。
- `product-redesign-target.html` 与 archive 内的两份 HTML 均为自包含文件（零外部引用），双击可开。
