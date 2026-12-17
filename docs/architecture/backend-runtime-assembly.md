# 后端装配与运行时合同

## 一条主链

`NikkePlugin` 校验宿主版本并注册命令。宿主工厂 `build_astrbot_assembly` 接收 `core.container.create_container` 创建的唯一业务容器，返回适配器、展示、运行时和命令处理器。工厂不启动调度或打开端口：`NikkePlugin` 完成路由后，先挂桥再启动。业务容器不监听端口、不创建第二份 AstrBot 宿主；QQ 与大厅/工作台复用其中的应用服务。

```text
AstrBot nikke / nikke_hash_prefix / on_nikke_poke
  → 宿主装配 → 适配器和命令 handler
  → application/features → 由 core/providers 注入的外部适配器

BindingWebService → ShiftyPad / Arena / Hall / Workspace
  → 同一应用与同一 store、BlaBlaClient、AssetManager
  → PortalHostBridge → 原会话的已授权 QQ 回推与 T2I
```

各入口正常化参数与鉴权后再进入用例；所有网络、数据库与渲染资源在原边界分离。保留 `container.ServiceContainer` 旧导入与正式宿主注册，不另设动态转发、全局容器或第二个调度器。

## 装配和生命周期的顺序

- 每实例仅创建一套 store、client、assets、coordinator；`PortalResources` 管同一份 session store 与 bridge。工作台、大厅、命令 handler 不得偷偷构造副本。
- 先完成依赖与全部路由安装，再挂 PortalHostBridge，最后启动 RuntimeCoordinator。初始化开始后不再装配新资源。目录快照从同一加载回调投递给战役等消费者。
- 关闭先阻止接新工作并取消已跟踪的工作；按依赖顺序停网页、清网页会话、结束估伤、素材、语音、反馈、日程，最后关客户端。重复关闭不重复清已完成的资源；若未完成或超时，应留在可重试状态，不报完全关闭。
- 不将公开管理、通知或账号回推统一成绕过原有权限的新 API；不改默认开关、QQ 中文提示/输出形状、网页路径及 JSON 字段、模板或 CSS。宿主端也不改全局唤醒前缀。

## 待合并分支的边界

- #155 保留 3 个素材运行时连接点：调度可重试元数据任务、目录成功后记录官方身份、只读健康诊断。账号命令的素材诊断使用装配的同一资产管理器及当前目录；把该调用迁入新装配，而不是在精简后的 main 里重建对象。
- #159 的统一路由与兼容别名不再变化；#161–163 的订阅状态、日程原子发布和估伤证据仍留在各自后端模块。网页、卡片 PR 不被合入这一结构改动的文件 diff。
- 在独立合成验证树上复验这些接口，不改正在审阅的 PR、不覆盖/合并生产。

## 验收

离线 golden smoke 运行真正的 `NikkePlugin` 注册入口、容器和协调器；仅替换网络/外发/计时的边界。验证公共路由保留、共享依赖身份、挂桥先于监听、目录预热、调度只启一次、关闭顺序与幂等；额外运行已有架构门禁、指令路由、数据读写权限、调度时区/推送、故障恢复测试，并检查宿主注册精确参数与旧容器导入身份。新宿主装配验证树设置 `NIKKE_EXPECT_AST_HOST_ASSEMBLY=1`，验证工厂返回时任务尚未启动且桥尚未绑定。合入 #155 的验证树开启 `NIKKE_EXPECT_ASSET_FRESHNESS=1` 额外覆盖素材后台交接、健康展示和管理员只读命令。未验证真实成员、账号、外部 API 或线上发送。
