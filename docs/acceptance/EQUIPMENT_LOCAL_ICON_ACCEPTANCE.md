# 角色卡装备：冷缓存图标补路由

范围：基于原插件 `819f24c`，不修改图片、UI、装备 ID 表、远端配置或目录刷新逻辑。

`StaticDataRegistry` 已有精确映射，但旧代码只在本地搜索 `equipment/<id>.png`，实际的 `assets/blablalink/icon/equip/<登记名>.webp` 只用于拼接官方远端地址。于是首次安装和离线运行把仓库已有的装备图画成占位。修复后，已登记 ID 按以下顺序查询：

1. 仍先查历史按 ID 缓存。
2. 读取按原注册表命名的本地图标，复用现有受限缓存路径、格式和大小校验；命中不需要复制到运行目录，也不触网。
3. 本地均缺失时继续走相同官方下载地址、联网开关、下载预算和原槽位降级。未知 ID 不转为资源名，不能命中数字残留缓存或装备通用下载配置。

| 空缓存，远端关闭 | 旧版输出 | 候选输出 |
| --- | --- | --- |
| `3100901`（火力型）| 头槽占位 | 仓内 `icn_equipment_head_attacker_t9_3.webp` |
| `3131001`（辅助型）| 同一个占位 | 仓内 `icn_equipment_head_supporter_t9_3.webp` |

同时核验了直接 `AssetManager` 查询、正常角色卡素材预取，以及角色卡 payload 真实装备 Data URI。保留历史热缓存优先级，验证损坏缓存回落到真实内置图，缺本地的离线/在线路径与未知 ID 的拒绝猜测。一次仓库扫描中 124 条登记映射全部和相应内置源的 RGBA 像素逐字节一致。没有检查真实 QQ 或现网账号。

```sh
python -m pytest -q tests/test_equipment_local_icons.py tests/test_asset_manager.py tests/test_static_registry.py tests/test_card_builder.py
```

64 项测试及 17 个子测试通过，实际 IP/DNS 请求 0 次。独立提交可回退，不含数据迁移。未部署。
