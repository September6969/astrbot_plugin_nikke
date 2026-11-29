# ShiftyPad 实时公开账号合同

验证窗口为 2026-11-28 23:37–23:52（America/Chicago）。维护者授权本轮验证其日服账号，并给出了官方 ShiftyPad 链接。记录中省略 UID、QQ、OpenID、完整链接、昵称、序列号和隐私响应中的非必要字段。读取使用无账号会话的 HTTP 客户端和临时 Edge 浏览器，未将账号信息交给第三方。

## 2026-11-29 身份纠错与实号对应

此前把“游戏 UID 转社区 OpenID”设成只读接入前提，并用社区用户名搜索的空结果支撑停止 UID 路线，证据与结论不匹配。现撤回这部分结论。原始匿名接口响应、本人网页登录证据及其限制仍有效。下表中的个人标识全脱敏，公开的应用和区服编号保留。以字符串传输各类长标识。

| 标识 | 本人样本、来源 | 语义与关系 |
| --- | --- | --- |
| NIKKE 游戏内 UID | 8 位，日服。上轮本人 ShiftyPad 的游戏绑定区显示，并与维护者提供值严格比对。 | 区服内游戏角色标识。可与经确认区服核对人物，不能截取或拼接成社区标识。 |
| BlaBlaLink 社区 UID | 维护者登录本人社区页，截图中昵称下方的 19 位 `ID` 与两种官方链接解码后的数字后段逐位一致。 | 本样本已闭环。`data.info.id` 是另一字段。只提交社区 UID 的官方解析路径仍未独立验证。 |
| Player Network 的游戏 OpenID | 官方开发文档的游戏账号标识。同一游戏的多个角色可共用。当前未读取维护者登录载荷中的具体值。 | 平台认证命名空间。官方文档区分游戏 OpenID 和登录渠道 UID。无法仅根据社区字段或相似名字断言其与某个 Web 登录值相等。 [官方 OpenID/UID](https://docs.playernetwork.intlgame.com/docs/Level-Infinite-Pass/OpenID/) |
| `intlOpenId`／`intl_open_id` | 授权链接解码结果的 19 位后段。与样本 8 位游戏 UID 不等。 | nikke-api 的游戏资料路由目标，和 `nikke_area_id` 组合。不是请求者的认证字段。 |
| 社区用户标识 `intl_openid` | `29080-<19 位后段>`，长度 25。匿名 `GetUserProfile` 的 `data.info.intl_openid` 与请求逐位相等。另有不同的 `data.info.id`，本样本匿名值仅两位。 | 前者用于本样本的社区读接口。短 `id` 的稳定性与绑定语义未验证。社区档案 `area_id` 是空串。 |
| `game_id` | `29080`，是本样本完整社会标识的前缀，也是 nikke-api 对自己查询会话使用的应用值。 | 应用编号，不是日服或游戏 UID。 |
| `area_id`／`nikke_area_id` | 本人官网证实为日服，源码约定的路由值为 `81`。匿名 `GetUserGamePlayerInfo` 没有返回可用于交叉确认的区服字段。 | 游戏角色路由。当前正向官网证据是日服名称，数字来源为源码，不从社区响应反推。 |
| 官方社区分享 URL 的 `openid` | 经 URL 解码，再 Base64 解码为上述完整标识。使用同一授权引用的 `/user?openid=…` 已正常打开本人社区页。 | 保留应用和后段的公开引用形式。 |
| ShiftyPad 分享 URL 的 `uid` | 维护者提供的 `/shiftyspad?uid=…` 同样 URL 解码及 Base64 解码，实际得到上述完整标识。 | 这个参数承载编码引用，不是短游戏 UID。两种参数只在已核对的样本及链接格式内等价。 |
| 登录会话 `uid`／`game_uid` | nikke-api 用查询者会话的 `uid` 填登录请求的 `game_uid`。当前插件从 `game_uid` Cookie 同名读取并写入验证结果。样本实际会话值未获取。 | 与查询者的 token 和认证渠道一同使用。字段名不足以证明等于游戏角色 UID，禁止将其用作社区 UID 的推断。 |

## 社区签名和 NikkeHub 实号复验

- **社区签名**。以同一授权身份匿名请求 `GetUserProfile`，HTTP 200、业务码 0，匹配的 `data.info.remark` 为字符串，当前样本是空串。同一响应的 `audit_remark` 为空，`is_audit_remark` 为 false。脱敏测试以随机值验证完整签名匹配，排除了审核字段、部分匹配、空值和错号。本人签名本轮没有修改。写入后何时能匿名读到及真实验证码往返仍待实测。
- **NikkeHub 已绑定**。维护者在本人繁中 `MY` 页面看到 BlaBlaLink 连动、日服、指挥官等级、上次同步时间及持有数 186。亲自点击「更新遊戲內資訊」后，页面提示「已讀取持有妮姬186名！」，角色名单页有「5分鐘後可更新」提示。首次截图的更新时间未变。下一次维护者手动刷新时，11 月 29 日页面显示的最后更新时间从 21:38 变为 21:58，并再次显示「已讀取持有妮姬186名！」及 5 分钟冷却。Network 同屏可见 `sync` 返回 HTTP 200、用时约 3.09 秒，`game-account` 与随后列出的 `me?_rsc=…` 也返回 200。以上确认 NikkeHub 页面完成一次手动同步。截图不含完整路径、请求方法或响应体，不能判断后端此次从哪个上游或缓存读取。
- **NikkeHub 角色数据**。列表和单角面板显示星级／核心、战力、协同作战战力、三技能等级、好感、收藏品、常规及竞技场魔方名称和等级、超限词条类型与数值。界面标注培养完成度与换算伤害为估算。现有绑定已生效，未重放首次提交、归属验证或首同步。自动更新设置和运行结果、同步请求细节与绑定区服参数值仍待补证。 [NikkeHub MY](https://nikkehub.com/zh-tw/me)
- **A→B**。维护者的原日服账号作为登录查看者，正常打开第一个公开测试目标的 ShiftyPad。单角详情 URL 的 `uid` 与第一个测试链接相同，页面右上登录头像对应查看者。目标昵称、日服和指挥官等级可见，游戏 `UID` 显示为 `-`。随后在现有 Edge 会话从目标社区游戏卡进入 `/shiftyspad/home`，实见 184 名持有角色、队伍战力、普通／困难主线与同步器，`My Nikkes → View all` 进入带真实练度的图鉴。单角页实见角色战力、装备等级和属性、逐槽超限数值、三技能显示等级、收藏品稀有度和等级、普通及竞技场魔方及等级。名单分页及完整性、技能非满级样本、前哨数值仍待核验。

### 两个补充目标的官方匿名对照

对维护者提供的两个分享链接分别发送一次 `GetUserProfile` 与一次 `GetUserPrivacySetting`，无账号会话。四次响应均为 HTTP 200、业务码 0。档案均返回与请求完全匹配的 `data.info.intl_openid` 与可解析的社区显示名，`remark` 均为空字符串。

| 目标 | 分享标识的数字后段 | 游戏卡 `show_my_game_card` | 持有角色 `show_nikke_info` | 前哨 `show_outpost_info` |
| --- | --- | --- | --- | --- |
| 第一个链接 | 19 位 | 1 | 1 | 1 |
| 第二个链接 | 20 位 | 0 | 0 | 0 |

两个链接均可精确地以字符串解析完整社区标识与后段。第二个账号个人页显示 ID 尚未独立核对。使用同一已登录查看者打开第二个目标的社区页，社区档案可见，游戏卡没有显示。访问该目标的 ShiftyPad 分享页显示 `Please link your character.`，未出现游戏资料或角色库。第二个目标的游戏角色关联状态无法独立确认，因此对照不能证明隐藏完全由隐私开关造成。

### 官网正常访问的浏览器请求路径

使用 Edge 浏览器资源记录，在浏览器执行普通读操作后按官方 API 域名提取路径。以下是本次确实观测到的路径。资源记录不含请求方法、请求体、响应业务码或报文。既有源码中的参数仍作为独立证据，未从浏览器资源记录反推。

| 正常页面流程 | 观察到的请求 | 页面实际数据 |
| --- | --- | --- |
| 第一个目标的社区页 | `User/GetUserProfile`、`User/GetUserPrivacySetting`、`User/GetUserGamePlayerInfo` | 社区资料和目标公开游戏卡。 |
| 点目标公开游戏卡进 `/shiftyspad/home` | `Game/GetUserProfileBasicInfo`、`Game/GetUserCharacters`、`Game/GetUserProfileOutpostInfo` | 游戏基础、持有数、同步器、主线与角色卡。前哨路径已观察，尚未确认跨号响应或具体前哨数值。 |
| `My Nikkes → View all` 与单角详情 | `Tools/GetNikkesOrder`、`Tools/GetUserNikkesOrder`、`Game/GetUserCharacterDetails` | 角色图鉴、目标角色等级及练度、单角技能／收藏品／魔方／装备超限面板。 |

本次正式官网 UI 与 nikke-api 已公开源码的社区基础、角色名单、单角详情和前哨接口路径相符。该源码所用 `intl_open_id`、`nikke_area_id`、`name_codes` 尚未用本次浏览器请求体逐项核验。官网界面本身提示其他用户默认不能看「My Resources」「My Nikkes」，可在隐私设置开启。普通网页登录跨号读取已验证，插件服务端程序化查询、同步及保留的授权仍待核实。

## Phase 3 Python 原型与归属实证（2026-11-29）

- `scripts/audit/shiftypad_probe.py` 复用 `BlaBlaClient` 的请求隔离、HTTP 错误和业务码解析。匿名模式只发送社区档案和公开设置两个只读请求。输入原日服本人已核实的 19 位社区 UID，两次业务码 0，用时 3.640 秒及 0.906 秒，共 4.546 秒。输入已授权第二个目标的 20 位分享后段，两次业务码 0，用时 2.168 秒及 0.905 秒，共 3.073 秒。两次均用字符串构成 `29080-<社区 UID>`，服务端返回完全相同的完整社区标识。游戏 UID 未参与。
- 维护者亲自修改本人官方签名。匿名 `GetUserProfile` 2.342 秒内读到与随机挑战完全一致的 `data.info.remark`。原子消费并写入隔离 SQLite 归属记录。同一挑战二次消费被拒绝。隔离归属库只保留已验证的社区身份、验证时间和临时测试主体。随后已通知维护者恢复原签名。
- Python 的认证游戏段已实现，尚未运行。维护者当前只有普通绑定和浏览器会话，未提供独立研究查询会话。过去浏览器跨号样本的 184 名持有及单角练度仍是网页实证，不能填入 Python 返回行数或字段覆盖率。
- 独立会话由维护者在本机隐藏输入，仅交给一次性研究进程。`GetUserInfoNew` 核对查询者与目标不是同一账号，`GetUserGamePlayerInfo` 以长号取得目标路由，以预先核对的目标角色名和区服交叉检查。请求正文不使用查询者的身份作目标。目标游戏 UID 无已核实的响应来源，仍报告待验证。

| 原型合同 | 请求和响应边界 |
| --- | --- |
| `GetUserProfile`、`GetUserPrivacySetting` | 匿名 POST，`intl_openid` 为完整社区标识。读取 `data.info.username`、`remark` 与完整身份回显。权限单独读取 `show_my_game_card`、`show_nikke_info`、`show_outpost_info`。 |
| `GetUserGamePlayerInfo` | 参考固定版本源码的认证 POST，`intl_open_id` 为长数字字符串，读 `area_id` 与目标角色名核对。实际认证响应待证。 |
| `GetUserProfileBasicInfo`、`GetUserProfileOutpostInfo` | 源码所见 POST 字段为长号 `intl_open_id` 及整数 `nikke_area_id`。候选响应为 `basic_info.lv/team_combat/character_count/progress_normal_campaign/progress_hard_campaign` 和 `outpost_info.infra_core_level/outpost_battle_level/synchro_level`。 |
| `GetUserCharacters` | 同一游戏路由。`characters` 按 `name_code` 判重，统计 `lv/combat/grade/core` 真值的覆盖。 |
| `GetUserCharacterDetails` | 附 `name_codes`，只取已返回的持有角色。统计技能、装备槽、收藏品与魔方字段，超限词条仅在 `state_effects.function_details` 有值且 ID 对应时计入数值覆盖。默认抽查 3 名，上限 20 名，无自动重试。 |

隐私开关已记录原日服绑定账号的开启基线。签名复测后再次匿名读到游戏卡／持有角色／前哨为 1／1／1。尚未观察到同账号关闭态、认证拒绝或缓存传播。因此第二账号的 0／0／0 仍只作另一账号的设置样本。

认证原型开始及返回前都读隐私设置。不确认公开的栏目不发相应请求。权限变化或重查失败时不返回游戏数据。社区归属记录与游戏快照分别存储。已有完整绑定保持原行为。

## 当前官方读取合同（身份纠错后）

本轮在同一个已授权、栏目为公开的日服账号上只做低次数无会话读取。游戏路由值来自当前 nikke-api 源码，单角使用上轮本人列表实见的角色及仓库角色目录的 `name_code`。全部是 POST；HTTP 200 需要与业务码同时读取。

| 端点 | 本轮请求身份 | 本轮结果与分类 |
| --- | --- | --- |
| 社区 `User/GetUserProfile` | `intl_openid` 为完整带前缀字符串 | `0`，`data.info`，返回同一完整标识。当前适配器正确读取社区显示名；响应不提供真实角色名单或日服路由。 |
| 社区 `User/GetUserPrivacySetting` | 同一完整 `intl_openid` | `0`，两项公开值均为 1。可验证目标的公开设置，游戏资料端点另设会话门禁。 |
| 社区 `User/GetUserGamePlayerInfo` | nikke-api 的 `intl_open_id` 为长数字字符串 | `103001`、`code_type=2`、null。上轮带前缀旧参数同样失败。这是此无会话请求的账号上下文错误，不能验证有会话时两种参数都合法。 |
| 游戏 `Game/GetUserProfileBasicInfo` | `intl_open_id` 为长数字后段，`nikke_area_id` 为整数 81 | `300001`、`code_type=1`、null。复现会话门禁。 |
| 游戏 `Game/GetUserProfileOutpostInfo` | 同一目标及区服 | 同为 `300001`，当前无会话前哨不可读。 |
| 游戏 `Game/GetUserCharacters` | 同一目标及区服 | 同为 `300001`，当前无会话名单不可读。 |
| 游戏 `Game/GetUserCharacterDetails` | 同一目标及区服，加实际角色的 `name_codes` 数组 | 同为 `300001`，当前无会话角色详情不可读。 |
| 官方社区 `User/SearchUser` | 上轮只把短游戏 UID 传给 `user_name` | `0`、空列表，属于社区用户名入口的单样本结果。没有以社区 UID 把它当作 ID 搜索做试探。 |

社区端点使用 `/api/ugc/direct/standalonesite/`，游戏端点使用 `/api/game/proxy/`。源合同与实际错误一致支持“这些已知游戏路径有会话门禁”。由于拒绝可能发生在下游目标校验之前，`300001` 本身不能证明全部参数已被上游接受。路径、参数命名、身份类型和隐私拒绝分别记账。当前未捕获到授权本人浏览器的游戏成功响应体，已登录本人 UI 的实际字段见 [访问矩阵](PUBLIC_DATA_ACCESS_MATRIX.md)。 [已读源码](https://github.com/leegunwoooo/nikke-api/blob/83eeac13d8bddfe51f2846f2926fb5e89f8e7548/src/factory.ts#L2027)

## Phase 2B 对照和修正（2026-11-29）

- **匿名**。使用修正后的真实适配器重新访问同一个已获授权的目标。返回 `ShiftypadCommunityProfile`，社区显示名和签名字段来自匹配请求的公开引用。Web 预览只输出显示名。此复测直接调用官方接口，未使用注入 transport 或测试夹具。
- **A 查看 B**。维护者只有 B。没有登录专用 A，所有跨账号字段保持 `NOT_TESTED`，没有用 B 替代 A。
- **B 本人**。保留既有浏览器登录，打开同一公开社区形式，见到本人操作和游戏卡。在正常官方界面点击游戏卡后，确认日服与游戏 UID 相符。查看持有名单、两名角色（其中有低养成、非满级技能样本）、装备效果、两类魔方、同步器和主线。前哨独立明细未验证。只记录字段能力，不记录账号值和登录态请求信息。 [逐项矩阵](PUBLIC_DATA_ACCESS_MATRIX.md)
- **解析修正**。以 `data.info` 的完整社区标识核对目标，再读取 `username` 与内部 `remark` 字段。两种官方链接统一使用完整标识作为社区请求的 `intl_openid`。界面明确显示社区资料，不发绑定令牌；同步拿到这个类型会将旧游戏快照标为过期，不能替换为“同步成功”。游戏基础、名单和详情仍各自需要已支持的真实来源。 [官方适配器](../../integrations/shiftypad/official.py) · [回归测试](../../tests/test_shiftypad_fetcher.py)

## 2026-11-28 实网观察（修正前）

| 验证项 | 结果 | 结论 |
| --- | --- | --- |
| 确认可用的现有绑定 | 用生产机上已配置的 SSH 连接，以 SQLite `mode=ro` 对指定 `game_uid` 执行一次 `SELECT EXISTS`。未命中，未读取其他账号字段或任何凭证，也未改动配置。 | 此前审计未定位到该 UID，本次按当前字段进行了最小核对。无完整绑定的实时身份对照。 |
| 无目标网页及官方分享 URL | 匿名访问 `/shiftyspad/home`，HTTP 200，显示登录查看游戏数据和隐私说明。授权原始 `/shiftyspad?uid=…` 与同引用的 `/shiftyspad/home?uid=…` 初次均 HTTP 200，仍显示登录提示，无目标游戏 UID，未观察到目标账号读取。截图更新后的原始页重测遇到浏览器超时。 | 分享链接和解析器格式有效，网页返回成功不能视为取得了游戏角色资料。 |
| 链接取公开身份 | 查询串 URL 解码后，Base64 解出应用前缀与长账号标识；现有解析器接受维护者链接并给出一致的标识。公开社区资料响应的 `data.info.intl_openid` 与它一致。 | 证实公开引用对应社区账号。深层游戏接口没返回角色 UID，社区响应里的 `area_id` 与日服路由候选值不一致，不能从该字段确认游戏区服。 |
| `POST /api/ugc/direct/standalonesite/User/GetUserProfile`，空对象 | HTTP 200，JSON 文本，业务码 `1200103`，`msg` 为 `user openid is required`，`data` 是 null。 | 有路由及业务参数校验。 |
| 同一端点，传 `{"intl_openid": "<来自官方分享的带前缀标识>"}` | 按现有适配器请求实际联网，无 Cookie、Token 或 Authorization。HTTP 200，`text/plain; charset=utf-8` 中的 JSON 约 1.1 KiB。业务码为 0，`data.info` 为对象。当前适配器随后抛出 `ShiftypadUpstreamError`。 | 可无登录读取社区公开摘要。适配器的 `_nested_mappings` 漏掉 `info`，且单次基础响应不含角色库、技能或装备。只补昵称字段不足以开启游戏账号功能。 [解析](https://github.com/September6969/astrbot_plugin_nikke/blob/9f463442ca33e7ebca4860afab6e3b357fd4eebf/features/shiftypad/fetcher.py#L52) |
| `POST .../User/GetUserPrivacySetting`，同样的 `intl_openid`，无凭证 | 23:46 左右初次业务码 0，观测 `show_nikke_info=0`、`show_outpost_info=1`。收到维护者的当前设置截图后，23:50 左右复测为 `show_my_game_card=1`、`show_nikke_info=1`、`show_outpost_info=1`，与界面已开启且 “Visible to all” 对应。两次均 HTTP 200、`data` 直接包含整数设置。 | 公开设置可匿名查询，观察到了公开可见状态变化。单个账号只覆盖已观察的值，完整枚举、关闭行为和传播时延未验证。 |
| `POST .../User/GetUserGamePlayerInfo` | 分别按两个已读实现用长数字 `intl_open_id` 与带前缀的 `intl_openid`，匿名均 HTTP 200，`code=103001`、`code_type=2`、`data=null`。带前缀请求观察到 `MetaData no user account`。 | 已测试调用形态均未匿名返回游戏 UID、区服或角色路由。 |
| 公开社区链接形式 `GET /user?openid=…` | 用同一授权号的同一编码引用访问，页面 HTTP 200。页面实际发出上述三个社区端点，依次出现 `code=0/data.info`、`code=0/设置`、`code=103001/data=null`。页面未显示游戏 UID/角色库/前哨。 | 与直接请求互相印证，社区资料、隐私元数据和游戏角色是三步。 |
| 可见性确认后的基础资料和持有名单 | 当两项公开值均为 1，以已验证共享 ID 的长数字部分及日服路由候选 81，依次请求 `POST /api/game/proxy/Game/GetUserProfileBasicInfo`、`GetUserCharacters`。各一次均 HTTP 200、`code=300001`、`code_type=1`、`data=null`。基线完整账号客户端把 `300001` 归入会话失效。没有可用游戏角色身份或角色行返回。 | 在已明确公开的同一账号上，已知官方游戏接口接受到达但拒绝无会话读取。这个结果无法排除另有受支持的官方路径。 [现有会话分类](../../integrations/blablalink/client.py#L403) |
| 真实游戏 UID 独立查询 | 官方匿名页的普通搜索与 “User” 标签实际调用 `POST .../User/SearchUser`，请求字段为 `user_name`（输入已授权的游戏 UID）、`next_page_cursor`、`limit`。HTTP 200、业务码 0，`data.list` 为空，带 `page_info`。没有使用分享 ID 查询该搜索结果。 | 这是该页面的社区用户名搜索，和不能证明通用 UID 解析是两件事。在已核对的正常匿名入口没有可复用 UID 解析合同。 |
| 取消公开、错误目标、超时、限流与兼容性 | 真实隐私关闭后的旧快照、错误区服、过期/被撤销链接未操作。未将错误 UID、假 OpenID 或多区服范围发送上游。未诱发 HTTP 429，浏览器超时未当作接口超时契约。离线代码目前将传输异常和 HTTP 429 归上游错误，不读 Retry-After；未知 JSON 结构或业务错误不会进入已验证导入。 | 保留在后续回归矩阵。使用离线受控故障测试覆盖超时、429、错误码、身份冲突和返回变更，配合授权实机证明权限撤销实际效果。 |

`...` 在上表指 `/api/ugc/direct/standalonesite`。验证期间未执行签到、资料或隐私变更、账号绑定、换绑、解绑、凭证续期、QQ 发送或部署。截图只提供公开性佐证，未复制进仓库。

## 脱敏字段合同

以下 JSON 是字段类型、最小必要结果和诊断码的结构化记录，`<...>` 是脱敏占位符。供后续契约测试提炼，不能把它作为正向实服数据或与测试账号硬编码绑定。

```json
{
  "get_user_profile_ok": {
    "http_status": 200,
    "code": 0,
    "code_type": 0,
    "data": {
      "info": {
        "intl_openid": "<string; matched request>",
        "area_id": "<string; game routing unverified>",
        "username": "<string>",
        "role_name": "<string; game role ownership unverified>",
        "avatar": "<string>"
      }
    }
  },
  "get_user_profile_missing_reference": {
    "http_status": 200,
    "code": 1200103,
    "data": null
  },
  "get_user_privacy_setting_owner_visible": {
    "http_status": 200,
    "code": 0,
    "code_type": 0,
    "data": {
      "show_my_game_card": 1,
      "show_nikke_info": 1,
      "show_outpost_info": 1
    }
  },
  "get_user_game_player_info_anonymous": {
    "http_status": 200,
    "code": 103001,
    "code_type": 2,
    "data": null
  },
  "get_user_profile_basic_info_or_characters_anonymous": {
    "http_status": 200,
    "code": 300001,
    "code_type": 1,
    "data": null
  },
  "official_user_name_search_for_authorized_game_uid": {
    "http_status": 200,
    "code": 0,
    "code_type": 0,
    "data": { "list": [], "page_info": "<object>" }
  }
}
```

| 能力 | 当前实证覆盖 |
| --- | --- |
| 社区摘要与身份 | 实号匿名确认可读，含社区用户名、头像字段、带应用前缀账号标识；不同 Web 变体的游戏层身份未证实。对外展示须筛选允许字段。 |
| 隐私元数据 | 实号确认相应字段可匿名读取。本次成功对照了全公开状态和整数值 1，未覆盖其他全部枚举和撤销延迟。 |
| 角色库、练度 | 已知游戏资料/名单接口匿名返回会话错误；没有读取到真实游戏 UID、人物列表、等级、突破/核心、战力、技能、装备/词条、魔方、收藏品或前哨数据。 |
| 错误码、限流 | 记录了三个针对所测路径的业务失败码。没有实际配额、SLA、直接复用许可或匿名名单的正向证据。 |

修正后的结论是保留匿名社区读取及已测游戏接口的会话门禁。社区 UID 查询按独立身份路线继续评估。本人官方页面在 Phase 2B 已验证游戏资料显示；专用查询账号跨号能力及部署许可仍是独立门禁。第三方能在调用者无凭证的条件下展示练度，与其服务端持有游戏会话的事实一致。见 [来源研究](PUBLIC_ACCOUNT_SOURCE_RESEARCH.md) 与 [实施计划](PLAN.md)。
