# 统一账号接入基线审计

审计时间为 2026-11-28（America/Chicago）。远端 `main` 基准为 [9f463442ca33e7ebca4860afab6e3b357fd4eebf](https://github.com/September6969/astrbot_plugin_nikke/commit/9f463442ca33e7ebca4860afab6e3b357fd4eebf)，提交时间 2026-11-25 11:56:38 CST。审计开始时 `E:/Nikke_Plugin` 干净，位于 `codex/nikke-arena-integration` 的 `55e6eba`。在 `E:/_codex_work/unified-account-access` 从准确的远端提交建立独立分支 `codex/unified-account-access-research`，避免把本地竞技场或既有 NikkeHub 工作树当成 main。

## 身份纠错附注（2026-11-29）

`ShiftypadIdentity.openid` 目前代表链接解出的完整社区标识，`uid` 用作短游戏标识。现有官方社区适配器的 `GetUserProfile/intl_openid` 已实测成立。需求若是读取游戏资料，需要另用该类接口的目标路由身份和会话，避免把社区成功作为游戏成功。解析只支持 ShiftyPad 路径，对仅含编码 `openid` 的链接、社区资料链接、独立社区 UID 支持不足；多参数优先级、冲突、对外可逆的 `source_url` 和完整绑定从 `game_uid` 会话键获取角色身份，都属于需要单独测试的点。记录详见 [实网合同](LIVE_PUBLIC_ACCOUNT_CONTRACT.md) 与 [源码对照](PUBLIC_ACCOUNT_SOURCE_RESEARCH.md)。本轮没有进一步修改业务代码。

## Phase 2B 变更核对（2026-11-29）

本轮仍基于同一个远端 main 提交。对官方适配器实施最小修正。严格读取 `code=0` 的 `data.info`，校验返回的社区标识等于请求引用，只保留社区显示名。旧推测字段已从这条官方适配器移除。Web 的社区预览没有绑定令牌，社区返回不能刷新游戏快照，旧快照标记过期后从角色读取入口排除。没有新增托管 provider、生产配置或游戏快照持久化格式。[解析](../../features/shiftypad/fetcher.py) · [HTTP](../../integrations/shiftypad/official.py) · [Web](../../integrations/web/shiftypad_service.py) · [存储](../../features/shiftypad/storage.py)

Windows Python 3.14 定向回归 54 通过、4 失败，失败项与上轮 baseline 相同。架构门禁、仓库配置的 mypy（38 个源文件）、编辑页 JavaScript 语法检查和 `git diff --check` 通过。实网复测授权的分享链接成功返回仅含显示名的社区类型。这些结果不表示基线四格 CI 已重新运行。 [本轮实网与门禁](SERVICE_ACCOUNT_FEASIBILITY.md)

## CI 与本地复核

| 检查 | 精确基线结果 |
| --- | --- |
| Python 3.12 和 3.13 × AstrBot 4.24.0 和兼容范围 `>=4.24,<5` | 四格均为 23 失败、2400 通过、4 跳过、667 个 subtest 通过 |
| Node 扩展、Spine 辅助模块、Spine 4.0/4.1 Worker 构建及官方肖像验证 | 对应 CI 作业通过 |
| architecture_metrics、mypy | CI 静态门禁通过 |
| Spine Phase 3A 批量候选 dry-run | 仅手动，基线运行跳过 |
| GitHub Scheduled 安全分析 | Actions、Python、C/C++、JavaScript/TypeScript 四项成功 |
| Windows 本地定向检查 | 以包名加载准确基线，使用本机 Python 3.14，覆盖 ShiftyPad、愿望单、养成历史和双门户共 49 项，45 通过、4 失败。初次直接运行因工作树目录名与测试包导入名不同收集失败，修正导入路径后得出本结果 |

四个本地失败均在 `test_shiftypad_shared_readonly.py`，与远端失败一致。断言涉及愿望单的只读来源、未绑定、手工来源和空名单提示文案。对应测试在愿望单断言即停止，因此此组合运行不足以证明后半段的突袭结果。远端其余失败包括竞技场输出/断言、公告、日历、自动签到偏好、帮助和攻略，不能整批视作纯文案。发布分析要保持跨用户、公开群隔离和账号权限断言，优先修复或单独归因已有失败。当前分支仅作文档审计，远端矩阵的失败发生在本轮改动之前。[CI](https://github.com/September6969/astrbot_plugin_nikke/actions/runs/45670042207) · [Scheduled](https://github.com/September6969/astrbot_plugin_nikke/actions/runs/45689748897)

## 入口、数据和隔离（main 原始状态）

| 模块 | 准确基线观察 | 建议 |
| --- | --- | --- |
| [公开 UID／手工档案](../../features/identity/public_profile.py#L39)，[命令](../../application/commands/shiftypad.py#L31) | UID 命令只做 6–12 位数字校验并与调用者当前完整绑定的 `game_uid` 自比对。无上游调用，也无区服查询。手工昵称、等级、备注只按机器人用户保存；ShiftyPad 解析器的 UID 校验范围又是 5–12 位。 | 当成说明和兼容入口。今后在已验真的输入类型上共用校验，手工档案继续保留独立用途。 |
| [ShiftyPad 解析器](../../features/shiftypad/identity.py#L85)，[装配](../../core/providers/shiftypad.py#L24) | 解析裸长 OpenID、官方 HTTPS 链接的原始 `openid` 或 Base64 `uid`，或精确匹配运营者本地 UID＋区服表。映射只验证格式和自报来源，`uid_standalone=True` 只代表本地映射命中。链接与 UID 同填时链接优先，其余输入没有交叉核对。仅 Base64 `openid` 的链接、`/user` 和裸分享 ID 的接受范围不统一。 | 扩展现有解析器，保留来源和验证态，冲突时报明确错误。未验真样式不启用。现有映射不作为公开解析，也不从绑定凭证建库。 |
| [官方适配器](../../integrations/shiftypad/official.py#L27)，[解析](https://github.com/September6969/astrbot_plugin_nikke/blob/9f463442ca33e7ebca4860afab6e3b357fd4eebf/features/shiftypad/fetcher.py#L61)，[模型](../../features/shiftypad/models.py#L47) | 固定 URL、12 秒超时、关闭重定向、无账号凭证，单个 POST 发送 `intl_openid`。解析容忍多种猜测别名、业务码缺失和部分可见性缺失，接受有昵称但无名单的响应，随后直接把请求身份放入快照。未对照上游角色身份，`name_code` 与 `resource_id` 被混作同一键，候选字段也不能证明完整名单。当前模型只有基础档案加角色标识、等级、突破和战力。实网 `data.info` 不在现有解析候选中，直接导致授权样本失败。 | 将路径常量、协议和真实合同各放回现有分层。按能力逐段解析，以官方已验证字段确认身份和完整度。 |
| [第三方分享](../../integrations/nikke_api/share_profile.py#L45)，[命令确认](../../application/commands/shiftypad.py#L116) | 输入公开分享 ID，经用户确认后只发送该 ID 给 `nikke-api`，显示白名单摘要，无角色库、不入库。校验形状允许部分纯数字，用户仍可能误填游戏 UID。在配置层与 ShiftyPad 为两个默认关闭开关。 | 作为可选旧入口保留独立开关。若继续支持，统一只解析合同允许的分享 ID，明确发送给谁并保留事前同意。 |
| [只读存储](../../features/shiftypad/storage.py#L44)，[完整账号存储](../../core/storage.py#L256)，[身份模型](../../features/account/identity.py#L14) | 只读记录按 `shiftypad_readonly_v1:<actor>` 保存。完整账号走 `accounts`、绑定会话和加密凭证，已有绑定代次及 `(platform, area, game_uid)` 规范身份。只读路径不写完整账号表，也不绑定 Cookie。只读“同账号”目前按 OpenID 判定，缺少同一 OpenID 不同区服角色的隔离和跨来源身份判等。 | 复用规范完整身份和 SQLite 事务，给公开引用及绑定状态增加明确的代次与来源，禁止反向覆盖完整绑定。 |
| [导入 Web](../../integrations/web/shiftypad_service.py#L150)，[独立模板](../../templates/shiftypad_web/editor.js)，[双门户会话](../../features/web_portal/sessions.py#L126) | 现有三步为私聊链接、预览并确认、保存，支持手动同步和解绑。ShiftyPad 单独维护会话与模板。工作台已有短链、会话、CSRF、私有账户和工具 API，可复用；未装配只读快照。大厅基于功能目录服务匿名工具，适合上架能力说明。 | 将只读命令、旧入口和工作台共用一套应用用例及权限策略，新流程进入 `/workspace`。 |
| [注册目录](../../features/catalog/registry.py)，[反代](../../deploy/Caddyfile)，[现有验收](../acceptance/REAL_ACCOUNT_ACCEPTANCE.md) | 当前能力矩阵把 ShiftyPad 标为 BLOCKED、第三方分享默认关闭。仓库 Caddy 示例已跳过 ShiftyPad、绑定、工作台短链路径的日志。旧实机验收曾观察到宿主机只跳过竞技场短链，也未在当时的绑定库定位到本轮指定账号。 | 发布前以实际部署配置和脱敏日志验收为准，当前生产状态未复查。 |

## 业务调用与可复用范围

| 功能 | main 当前入口和账号依赖 | 适配已验证快照的最小变更 |
| --- | --- | --- |
| 我的资料卡 | [ProfileCommand](../../application/commands/profile.py#L119) 先读完整绑定，走资料聚合与 T2I，和工作台 [load_profile](../../integrations/web/workspace_service.py#L391) 分别接入。 | 复用展示模型与图卡，公共字段单独可用；货币、资源等缺失项保持未知。 |
| 练度总览、单角色练度 | [CharacterCommand](../../application/commands/character.py#L84) 和工作台 [load_roster/load_character](../../integrations/web/workspace_service.py#L448) 使用完整账号聚合或网关，错误路径可能处理完整账号 Cookie。 | 可按能力复用目录、格式化和 T2I。名单摘要与详细卡独立判定，禁止为了补字段调用另一游戏身份或清除完整绑定。 |
| 愿望单 | QQ [calc_tools](../../application/commands/calc_tools.py#L284) 为手工、完整、近期只读顺序。工作台 [tool_wishlist](../../integrations/web/workspace_service.py#L719) 在手工和完整账号之间选择。只读缺失突破用 0 代填并提示。 | 共享推荐器；要求完整持有及已知突破才执行正式推荐，移除只读的缺失值代填。手工仅按明确的手工模式运行。 |
| 同步器 | [calc_tools](../../application/commands/calc_tools.py#L65) 与工作台 [sync_context](../../integrations/web/workspace_service.py#L764) 可手工计算，账号模式依赖完整资料和资源。 | 可按已知等级计算目标成本；只有实际资源和必要前哨信息齐备时才做个人可升或时间估算。 |
| 洗词条 | `calc_tools` 与工作台 [tool_overload](../../integrations/web/workspace_service.py#L888) 有静态/手工模式，读取本人实际词条时走完整角色详情。 | 复用建议规则。要求实际装备、属性与词条映射，继续提供手工和静态模式。 |
| 养成历史 | [growth](../../application/commands/growth.py#L22)、[toolbox 记录](../../core/providers/toolbox.py#L114)、资料卡 viewer 使用 actor 和游戏身份键，支持清除和代次。 | 复用差异算法，以来源授权、同游戏身份和共同可比字段建历史。公开撤销只清对应公开来源。 |
| 竞技场 | [ArenaRosterProvider](../../features/arena/roster.py#L26) 持有过滤依赖完整账号角色库，珍藏变体另依赖缓存详情。另有手工/全角色沙盒。 | 复用队伍计算与模板，只有完整有效名单可过滤。名单不能确认珍藏变体时保持未知，限制在私聊/工作台已有权限。 |
| 单人突袭编组与估伤 | QQ [SoloRaid](../../application/commands/solo_raid.py#L126) 接手工、完整或近期只读。只读编组包含缺值默认与启发式。工作台 [solo_raid_build](../../integrations/web/workspace_service.py#L626) 走完整账号或手工。估伤另有固定外部引擎及运行约束。 | 共用编组、目录及现有引擎。名单可做持有范围编组；精细排序和估伤需真实等级、突破/核心、技能、装备/词条、魔方、收藏品及模型要求的面板和战斗条件。 |
| 完整账号写操作 | `application/commands` 中的签到、CDK 等写入路径从完整账号存储取凭证。 | 将只读 provider 限定为读取接口；写入用例保持完整授权与已有配置、会话验证、群私聊规则。 |

## 上线前要修复的安全与生命周期问题

这是基于源代码的防御性审查。旧单独页面已有每会话 30 次/分钟、16 KiB 请求体、短链摘要、同源 Origin/CSRF、HttpOnly Cookie、CSP、no-store/no-referrer、文本 DOM 输出和服务端关闭访问日志。完整部署的 TLS、安全 Cookie 和 Caddy 跳日志规则需要隔离环境复验。[Web 防护](../../integrations/web/shiftypad_service.py#L46) · [监听](../../integrations/web/service.py#L185)

| 级别 | 问题与影响 | 修复验收 |
| --- | --- | --- |
| 高 | [1] 同步在外部请求前取绑定，成功或失败都无条件覆盖；解绑、换绑、另一次同步可在等待期间改变状态。预览还在等待后写回读到的整张会话表，可能覆盖并发撤销或更新。 [存储](../../features/shiftypad/storage.py#L125) · [预览](../../integrations/web/shiftypad_service.py#L406) | 事务内校验 actor、来源、身份、会话/绑定代次与当前请求序号。用屏障测试旧成功、旧失败、解绑、换绑和会话撤销。 |
| 高 | [2] 确认隐私错误时沿用旧快照并标 stale，状态与失败响应仍可序列化旧快照；`roster_snapshot` 直接取存储值，绕过新鲜度入口。部分公开字段也未经校验即被接收。 [读取和失败处理](../../features/shiftypad/storage.py#L114) · [Web 同步](../../integrations/web/shiftypad_service.py#L494) | 隐私撤回即封禁所有相关读取、清预览/快照/衍生历史。网络错误仅保留可审计的过期状态，业务不会把它当成当前数据。 |
| 高 | [3] 请求身份被直接赋给响应，缺失受信响应 UID/区服对照。同一用户两个真实账号时 QQ 愿望单和突袭可从完整绑定回落至另一只读账号，用户无法显式选择。 [解析](https://github.com/September6969/astrbot_plugin_nikke/blob/9f463442ca33e7ebca4860afab6e3b357fd4eebf/features/shiftypad/fetcher.py#L126) · [愿望单](../../application/commands/calc_tools.py#L284) · [突袭](../../application/commands/solo_raid.py#L194) | 以验证的规范身份和已选来源授权读取，失败按能力和同身份降级。不同账号提示切换。 |
| 中 | [4] Web 的 `ready` 只看 stale 布尔值，QQ 期待 `fresh`，业务新鲜度另按 24 小时判断。公开开关主要保护 Web，QQ 读取存储的链路无同等统一判断。 [状态](../../features/shiftypad/storage.py#L93) · [命令](../../application/commands/shiftypad.py#L83) · [工具](../../application/commands/_toolbox_shared.py#L91) | 状态、有效能力和禁用由同一账号读口返回，迁移旧状态，验证停用即时覆盖全部入口。 |
| 中 | [5] URL 校验使用路径前缀，重复或冲突参数可歧义；典型来源 URL 自带可解码的长 ID，多处又对预览或状态返回它。只读固定目标且不随访输入 URL，现有代码未显示用户可直接选择出站 URL。 [解析](../../features/shiftypad/identity.py#L85) · [序列化](../../features/shiftypad/models.py#L56) | 使用精确协议/主机/端口/路径/参数白名单并校验重复一致性。对外展示独立窄类型，统一日志及预览脱敏。 |
| 中 | [6] 每会话限额不等于 actor 或全局出站预算；适配器常规 JSON 下载没有响应体上限、同步去重及专门的 429 冷却。 [限额](../../integrations/web/shiftypad_service.py#L245) · [出站](../../integrations/shiftypad/official.py#L41) | 设用户与全局阈值、连接/单账号并发预算、读取上限及有限退避，压测在隔离环境完成。 |

已知使用边界和上线判断见 [数据源研究](PUBLIC_ACCOUNT_SOURCE_RESEARCH.md)、[实时证据](LIVE_PUBLIC_ACCOUNT_CONTRACT.md) 和 [实施计划](PLAN.md)。
