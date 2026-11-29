# 公开账号数据源溯源

最后核对时间为 2026-11-29（America/Chicago）。证据按 **A 实网直接观察**、**B 第一方源码（对应具体项目）或官方文档**、**C 第三方运营方自述**、**D 未证实** 标记。浏览器页面或错误响应的 A 级证据只覆盖观察到的输入和结果。名单和详情的授权成功样本见单独的 [实时合同记录](LIVE_PUBLIC_ACCOUNT_CONTRACT.md)。

## 身份语义

| 标识 | 证据和工程含义 |
| --- | --- |
| 游戏数字 UID | 游戏角色可见标识，应该与区服一起核对。官方问题登记把 NIKKE UID 和所属服务器列为两个字段；本仓库的完整账号以 `platform, area_id, game_uid` 作规范键。当前没有证据支持截取、拼接或数值换算成 OpenID。 [官方 FAQ](https://www.blablalink.com/post/detail?post_uuid=8526697501366108450) · [本仓库身份](../../features/account/identity.py#L14) |
| `area_id`／`nikke_area_id` | 游戏角色路由，和普通昵称、页面语言、应用 ID 不同。nikke-api 源码的支持列表为韩 83、日 81、国际 84、北美 82、东南亚 85。自用 fixture 中的区服数字与它有差异，须以实际现场核对并分平台维护。台湾是否用独立路由、同 UID 在不同区服的实际分配规则仍未知。 [nikke-api 源码](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2358) |
| `openid`、`intl_openid`、`intl_open_id` | OpenID 泛指平台账号标识，字段拼写和形态由端点决定。公开源码里社区请求使用应用前缀加长数字字符串；另一组游戏请求使用解码后的长数字部分及区服。应按字符串处理，避免 JavaScript 数值精度问题。以完整账号登录的 `game_openid` 也可能还需解析到正式上游标识。本轮无权推定这些形态可互换。 [本仓库完整账号解析](../../integrations/blablalink/client.py#L427) · [nikke-api 解码](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/blabla.ts#L175) |
| 公开分享链接／分享 ID | 公开索引中的官方 ShiftyPad URL 可见 `/shiftyspad?uid=…`，也可见 `/shiftyspad/home?openid=…&uid=…`。样式中参数经 URL 查询串解码可承载 Base64 的带应用前缀账号标识。nikke-api 还说明 `/user?openid=…` 的 Base64 分享 ID。Base64 可逆，是运输形式。真实账号、公开栏目、链接有效性和归属仍需分别验证。以下只链接不含编号的官方入口，不复录索引样本。 [ShiftyPad](https://www.blablalink.com/shiftyspad/home) · [分享接口文档](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/API.md#get-apiuser) |

## 接口、鉴权与数据边界

| 来源、接口和方法 | 请求及身份 | 响应及可见范围 | 可用性、限流及证据 |
| --- | --- | --- | --- |
| BlaBlaLink `GET /shiftyspad/home`、公开分享页面样式 | 匿名访问官网普通页；目标分享链接含账号引用；使用浏览器正常 UI | 未登录且无分享目标时显示登录入口和隐私说明。默认隐藏“我的资源”和“我的妮姬”，页内也提示游戏数据约 5 分钟缓存。网页 HTML 可达不能当作获得目标资料。 | 常规页 HTTP 200，A；公开样式来自搜索索引，B；授权目标的正常浏览器访问同样只看到登录提示。站方接入许可需确认。 [官网](https://www.blablalink.com/shiftyspad/home) |
| BlaBlaLink `POST /api/ugc/direct/standalonesite/User/GetUserProfile` | 本插件与 Enikk 源码均用 `intl_openid`，Enikk 的 API 客户端可附全局 Cookie。本轮已实测空请求和授权分享引用的匿名请求。 | 空请求 HTTP 200、业务码 `1200103`、`data:null`。有效授权引用返回 `code=0` 和 `data.info` 的社区账号对象，不能确认游戏角色或名单。 | A 覆盖错误及社区账号成功合同，B 补充源码。实际速率、调用许可与其他错误码未证实。 [本仓库](../../integrations/shiftypad/official.py#L41) · [Enikk 源码](https://git.prototype-tata.dev/Wolfkid200444/Enikk/src/commit/93dc773b73c8f1fe20a6d786487dd3fd375005cc/src/services/apiStores/blablalink/client.ts#L174) |
| BlaBlaLink `POST /api/ugc/direct/standalonesite/User/GetUserGamePlayerInfo`、`GetUserPrivacySetting` | 社区账号标识。nikke-api 在其认证客户端发送 `intl_open_id`（长数字），本插件完整绑定链以 `intl_openid` 调用。 | 授权样本的游戏路由匿名返回 `103001`；隐私设置以同一带前缀 ID 匿名返回 `code=0`，全公开样本两项栏目字段均为 1。 | A 覆盖两端点的匿名表现，B 补充有会话实现。完整隐私枚举和官方限额未知。 [nikke-api](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/blabla.ts#L175) · [完整绑定](../../integrations/blablalink/client.py#L427) |
| BlaBlaLink `POST /api/game/proxy/Game/` 下的 `GetUserProfileBasicInfo`、`GetUserCharacters`、`GetUserCharacterDetails`、`GetUserProfileOutpostInfo` | 源码路径使用 `intl_open_id` 和 `nikke_area_id`；详情还传 `name_codes`。本仓库完整绑定与 nikke-api 都带已登录会话调用。 | 基础档案、持有名单、详情、前哨各有调用。nikke-api 源码把 `characters`、`character_details`、`state_effects`、`outpost_info` 分开；字段见下文。 | A 记录该账号公开两项后，匿名基础和名单均返回 `300001`；详情/前哨的已认证调用仅有 B 源码证据。正式速率未知。nikke-api 在其客户端识别业务限流码 `212000`。 [第三方源码](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2393) · [第三方限流处理](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/blabla.ts#L124) |
| NikkeHub `GET /me`、`/zh-tw/privacy`、`/zh-tw/patch-notes` | 韩国版个人页登录后输入 UID。运营方自述由自己的服务器通过 BlaBlaLink 公开信息功能查询，并使用验证码/确认记录验证归属。 | 声明覆盖指挥官、区服、昵称、星级/核心、等级、技能、好感、收藏品、装备等。其历史是每次更新时服务自己存储的差异，还含战力、同步器、前哨、主线、塔进度。 | A/B 为访客页面及第一方说明，账号接口路径、HTTP Method、服务器参数、是否有自己的官方会话或索引库、响应 JSON 和速率未知（D）。策略中说明按访问和不活跃状态同步，不能用其频率推断官方限流。 [个人页](https://nikkehub.com/me) · [隐私政策](https://nikkehub.com/zh-tw/privacy) · [更新公告](https://nikkehub.com/zh-tw/patch-notes) |
| NIKKE Lab `GET /api/account-service/status` 与在线导入 UI | 状态请求由无登录浏览器正常加载，不填目标。导入表单要官方分享链接或长账号 ID、授权确认及所需练度级别。运营方明确说先匿名检查公开设置，再由管理员维护的 BlaBlaLink 会话完成采集。 | 状态 HTTP 200，访客入口当时报告可用、连接存在、`verified=false`。在线导入要求“我的妮姬”及前哨/回收室在前后都对所有人可见。返回经过过滤的 build 输入或 OL 词条，浏览器可用官方 CDN 静态表算数值。账号导入动作、私有端点和原始上游响应未访问。 | A 为访客状态；B/C 为站方自己的流程说明。文档列访客每连接 10 分钟 60 次定向、1800 超额角色额度、6 次全库和页面内约 15 分钟复用。它们是 Lab 的额度。 [账户服务](https://nikkelab.com/account-service) · [隐私政策](https://nikkelab.com/privacy) · [导入 UI](https://nikkelab.com/simulator?workspace=import) |
| NIKKE Lab 浏览器书签、扩展、桌面采集 | 用户自行在官网建立会话，桌面方案使用专门浏览器 profile。浏览器/本地流程只把脱敏快照传回 Lab。 | 项目说明覆盖技能、收藏品、魔方、装备/OL、面板和角色进度。资料来自登录授权下可见字段及公开静态表计算。文档说与实服全量对照仍待完成。 | B/C。避免提交凭证可以做到；其采集本身依赖官网登录。工具和数据均应独立评估许可。 [账户服务](https://nikkelab.com/account-service) · [浏览器导入](https://nikkelab.com/account-import/companion) |
| leegunwoooo/nikke-api `GET /api/user`、`/api/user/:blablaid` 及 `/nikke`、`/nikke/:nameOrId`、`/nikke-builds`、`/roster` | `blablaid` 为 Base64 分享 ID/受支持的官方 URL，详情按名字或静态角色 ID；全库可给 `area`。调用该项目可不提供凭证；项目服务端通过自己的 BlaBlaLink 会话执行请求。 | 摘要、有会话读取的角色清单与详细数值、各服候选响应。名单与前哨为空、拒绝、错误值语义各异。全库路径省略区服可能遍历五服。本次只阅读源码/文档，没向站点提交用户标识。 | B。源码含凭证未配时 503、上游拒绝归一错误及限流；文档载明实例每分钟 30 次。外发 `no-store` 仍可能在 Worker 内部缓存账号响应 300 秒，不能承诺即时撤销。 [API](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/API.md) · [Worker 代码](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/worker/index.ts#L605) |
| 官方社区搜索 `POST /api/ugc/direct/standalonesite/User/SearchUser` | 普通搜索页的 User 标签，发送 `user_name`、分页游标和 `limit`。本轮仅提交获授权的游戏 UID 一次。 | HTTP 200，`code=0`、`data.list=[]`、`page_info` 对象。此入口以社区用户名搜索。 | A；该样本查询未匹配，不能作为数字游戏 UID 解析。速率和长期调用政策未知。 [官网正常入口](https://www.blablalink.com/) |
| 补充对照 Enikk `POST .../User/GetUserProfile`、`SearchUser` | 项目域文档描述全局 Cookie。源码中的 numeric ID helper 把输入当作长账号标识的数字部分，补应用前缀后检查 `GetUserProfile`；名字查询发送 `user_name` 与分页条件。 | 返回平台账号基本对象或名字搜索列表，不证明游戏内短 UID 直接解析。应用前缀试探也不是可发布的区服判定。 | B 为第三方项目固定快照。无权威 UID 映射或匿名证明，没有运行这些查询或试探多个前缀。 [域文档](https://git.prototype-tata.dev/Wolfkid200444/Enikk/src/commit/93dc773b73c8f1fe20a6d786487dd3fd375005cc/CONTEXT.md#game-directory-lookups) · [接口实现](https://git.prototype-tata.dev/Wolfkid200444/Enikk/src/commit/93dc773b73c8f1fe20a6d786487dd3fd375005cc/src/services/apiStores/blablalink/client.ts#L986) |

候选详情字段由 nikke-api 的已认证实现给出，包括角色编号、等级、战力、突破/核心、技能、好感、收藏品/珍藏、魔方、部位装备、超限词条与数值，以及前哨和同步器。公开静态表只能解释已取得的账号数值与角色 ID，无法补证持有、权限、身份或实时性。站方可展示的样例及数值范围不充当匿名正向合同。

## Phase 2B 数字 UID 和托管访问补充

| 入口或关系 | 核对结果 |
| --- | --- |
| 游戏好友搜索与玩家档案 | 官方日服隐私文件区分角色 ID、OpenID 和游戏好友数据。未找到由官方发布且允许插件调用的好友搜索或玩家目录合同，也没有通过正常游戏客户端实测 B 的 UID 搜索。即便将来验证站内/客户端能按 UID 找到玩家卡，也要另外证明能解析为同一社区公开引用且许可适用于本插件。 [官方隐私说明](https://nikke-jp.com/privacypolicy/children/index.html) |
| 社区用户名搜索 | 上轮官方网页的 User 标签以 `user_name` 接收授权游戏 UID，实号返回空列表。当前已验证的是社区用户名搜索行为。 [实时合同](LIVE_PUBLIC_ACCOUNT_CONTRACT.md) |
| 官方分享机制与身份关联 | 本轮按授权公开引用打开本人社区页，再通过页面自己的游戏卡进入 ShiftyPad。官网可见的日服游戏 UID 与 B 匹配，验证了从这条分享引用到该本人游戏角色的一次关联。没有验证匿名独立映射、跨号查询能力或通用规则。 |
| NikkeHub 的 UID 接入 | 更新公告展示只输入 UID 的产品流程。隐私政策使用 BlaBlaLink UID 的说法，披露服务端查询和账号归属验证码记录。本表是 Phase 2B 当时的记录；下文用公开前端已确认其产品输入为社区 UID。可复用的后端合同与许可仍未知。已定位合作询证渠道，未调用其后台或发送目标账号标识。 [更新公告](https://nikkehub.com/patch-notes) · [隐私政策](https://nikkehub.com/zh-tw/privacy) · [联系入口](https://nikkehub.com/contact) |
| NIKKE Lab 专用会话 | 其隐私说明明确写有管理员专用会话、在线采集的前后公开性验证和单独保存权限。项目提供经筛选的结果，不证明任意 BlaBlaLink 普通账号或自动化程序获得官方托管权。实际 A→B 对照因为没有 A 保留未测。 [NIKKE Lab 隐私政策](https://nikkelab.com/privacy) · [可行性](SERVICE_ACCOUNT_FEASIBILITY.md) |
| 官方通用开发者渠道 | Player Network 公布的账号和社交能力属于面向开发者的 SDK。已查阅的文档未公布 NIKKE 角色资料授权查询接口。 [开发者文档](https://docs-prod-new.playernetwork.intlgame.com/) |

## 2026-11-29 身份纠错后新增证据

### NikkeHub 的 UID 是社区编号

韩文版 MY 的公开绑定指南指向 BlaBlaLink 右上个人资料中的 UID，或社区个人页昵称下的 ID，明确区分游戏内个人资料 ID。说明给出约 18 位。公开前端解析器将 15–20 位纯数字、受支持的带前缀完整值、可解码的公开引用归约为长数字。指南明确支持 `/user?openid=…` 全链接。解析器另外有 5–14 位判定函数，函数存在不能证明短游戏 UID 可以正常绑定，也不能证明服务端接受 `?uid=` 的 ShiftyPad URL。当前样本的 ShiftyPad 值可以在本地解码，但未提交给 NikkeHub。

正常产品入口由韩文 MY 指向 `/me/game-account/verify`。访客访问该页面实测 HTTP 307，重定向到 `/login`；韩文 MY 页面 HTTP 200，仍呈现登录入口。公开客户端包含普通 link 和归属验证两条路径，提交 `uidOrUrl` 与 `areaId`。验证分支打开 BlaBlaLink 的签名/状态消息编辑页，用户按站点提示设置验证码后回到 NikkeHub 检查，客户端根据服务端的 verified 状态刷新绑定。加账号/服及 `ownerVerified` 为假的账号存在显式状态消息认证入口。未完成登录后的端到端交互，因此首次连接何时豁免或要求验证、验证码格式与校验算法仍未知。最小人工补证是已登录用户打开自己的绑定或已绑定页面，提供遮盖 UID、验证码及其他标识的截图。手动更新由页面触发服务端同步，队列状态通过后续检查取得。自动更新有设置开关及访问触发。NikkeHub 自述后端读取、持久化并生成养成历史。公告和政策证实角色等级、战力、突破／核心、技能、收藏品、服装、超限部位和部分词条展示；无该站实号返回体，不能断言全字段完整。

前端行为取自韩文 MY 正常加载的公共资产，构建标记 `3fa2cee292ac`，主要为 `2rvmfz40qpw3u.js`（指南及入口）、`2afwbb9u98rzj.js`（输入规范化）、`3ptqw5j5q4d9q.js`（客户端事务）、`133eu3bxg9v2_.js`（自动更新）。未调用其登录后接口、未发送测试号标识，也未读取私有后端。项目条款不授予复制其实现或复用私有服务的权利。可作为产品与字段证据，运营方与 BlaBlaLink 的授权须单独确认。 [韩文 MY](https://nikkehub.com/me) · [更新公告](https://nikkehub.com/zh-tw/patch-notes) · [隐私政策](https://nikkehub.com/zh-tw/privacy) · [使用条款](https://nikkehub.com/terms)

### nikke-api 固定提交的调用链

固定到 `83eeac13d8bddfe51f2846f2926fb5e89f8e7548`，依据实际源码，文档只作定位。

| 层 | 源码行为 |
| --- | --- |
| 身份与授权 | `decodeOpenid` 可取 `?openid=`、解码带前缀分享引用并返回后段，也接受纯数字字符串。该函数本身不识别游戏 UID，不能以成功解析当作官方身份验证。查询者凭证由项目自身持有，通过单独的 login 换会话并复用。目标长号用于后续 body，查询者的 `open_id` 和 `uid` 用于登入。 [blabla.ts](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/blabla.ts#L67) |
| 区服与资料 | 若无区服提示，带查询者会话调用 `User/GetUserGamePlayerInfo`，body 为目标 `intl_open_id`，从 `data.area_id` 取区服。再以目标长号和数值区服并行读取 `GetUserProfileBasicInfo` 及 `GetUserProfileOutpostInfo`，解析 `basic_info` 与 `outpost_info`。 [factory.ts](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2027) |
| 名单与详情 | `GetUserCharacters` 给 `characters`（`name_code/lv/combat/grade/core` 等）。单角先从持有名单匹配，再以单项 `name_codes` 查 `GetUserCharacterDetails`。多角先筛选/分页，当前源码按 200 个代码分块、并发 3，合并 `character_details` 与 `state_effects`。完整角色库路径按区服分组，可同时读取前哨和详情。批量行为与 API 文档部分旧数值有出入，以源码为准。 [单角](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2249) · [批量与全库](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2315) |
| 公开设置与错误 | 这几条用户路由没找到显式前、后双重调用 `GetUserPrivacySetting`；名单以服务端返回的 `1301002/1303002` 判断私有，前哨缺失可为 null，详情批次失败则报错。不能把这种错误映射当成本插件可继承的隐私检查。 |
| 缓存与限流 | 登入缓存按查询凭证标记，`300001/300004` 触发清会话并有限重试，`212000` 退避。Worker 源站请求有按 IP 的 60 次/分钟规则与 429；账号响应发给客户端时 no-store，边缘内部缓存 300 秒，区服记忆持久化 TTL 为 30 天。此为项目策略，不能推断官方限额或撤销时效。 [Worker](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/worker/index.ts#L337) · [绑定配置](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/worker/wrangler.toml#L12) |

### 由用户浏览器发起的快照

NIKKE Lab 的书签预览要求用户从导入页启动、在打开的官方窗口登录后点击保存的书签。原始请求留在官方页面的浏览器上下文，临时连接只回传过滤后的快照。普通工作台网页不能自行读取另一个来源的登录态或响应用于定时同步。书签公开文档只验证桌面 Chrome/Edge 的目标流程，移动端和 Safari 未验证。扩展是另一项桌面选项。本地 Account Service 在 Mac/Windows 的独立 Chrome 登录后生成脱敏 JSON，适合评估导出文件的 handoff，一键后台同步不属于该能力。该站自述 Mac 采集已确认，完整数值对照仍待完成，本轮未运行其书签或程序、未导入实号文件。 [书签](https://nikkelab.com/account-import/bookmark) · [扩展](https://nikkelab.com/account-import/companion) · [本地服务](https://nikkelab.com/account-service) · [隐私说明](https://nikkelab.com/privacy)

## 授权与采用结论

- BlaBlaLink 服务条款第 4、6 节授予范围受限的站内个人使用，并限制未授权程序、采集和再分发。玩家同意授权读取与服务方许可是独立条件。正式接入前应核对允许的客户端、运行方式、存储时长、向 QQ 展示的范围、撤销传播及限额。本文不将站点内可查看视为服务器集成许可。[官方条款](https://www.blablalink.com/compliance/termsofservice/en.html)
- NikkeHub、NIKKE Lab 与 nikke-api 的公开页面、公开代码或可访客访问的界面，没有给本插件提供调用其后台、转载其用户历史或长期缓存的授权。NIKKE Lab 的自有软件及原始内容保留权利；检查 nikke-api 固定快照文件树未见项目根许可证，查看源码与复制代码分别处理。只使用所需证据，不引入第三方托管账户作为运行依赖。[NikkeHub 隐私](https://nikkehub.com/zh-tw/privacy) · [NIKKE Lab 法律与许可](https://nikkelab.com/terms) · [nikke-api 仓库](https://github.com/leegunwoooo/nikke-api/tree/83eeac13d8bddfe51f2846f2926fb5e89f8e7548)
- 当前 **C** 已确认官方分享链接可取得匿名社区摘要及隐私设置，**D** 适用于未获成功合同的游戏角色及练度。程序运行和对外展示许可仍须核对。游戏 UID 转社区身份已移出接入前提。社区 UID 与官方分享链接作为两个有证据区分的输入方向，分别验收身份解析与可读字段。
