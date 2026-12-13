# 55 mm 六层 VL822 的 102 网重布与主电源复核

**原布局和偏移布局都在无人干预下重新接通 102 条网络，179 组待连接点全部清零。** 本次在[100 网基线](file:///E:/HomeProject/free-router/docs/outer-routing.md)上增加了 VCC_1V 和 VCC_3V3 的 50 个焊盘。VBUS_5V 和 GND 仍保留原有走线，允许满足约束的地孔移位和回流补孔。没有修改立创 EDA 在线保存版。

| 离线输入 | 目标 | 待连接组 | 求解结果 |
| --- | ---: | ---: | --- |
| [不保留引脚出线宽度](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-default.json) | 101 | 152 | 自动增加 3.3 V，保留 1 V 原布线 |
| [保留 12 个引脚的出线宽度](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-linked.json) | 102 | 179 | 全部接通，未移动器件 |
| [相同规则，预先偏移 CTX9、CTX10](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-linked-shift.json) | 102 | 179 | 第一次调整器件即选中两颗电容，沿 Y 轴移动 +8 mil 后完成 |
| [原布局复跑](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-check.json) | 102 | 179 | 与原布局第一次导出的走线文件 SHA-256 一致 |

[删线清单](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/input-102/withheld.json)记录 1,263 段走线、102 枚过孔、91 条预布线和 35 个预布孔的移除。DSN 中重复的 1,665 项布线记录也已移除。测试保留板框、封装、既有地网与 5 V、参考层、工程中指定的去耦电容归属和设计规则。选择 `--preserve-pin-widths` 时，[测试输入生成器](file:///E:/HomeProject/free-router/bench/withhold_pairs.py)只提取原设计中 IC 脚到过孔的线宽例外。生成的 `pin_escape_widths` 仅包含引脚名与线宽。不会复制方向、长度、路径或孔位。

## 框架改动

1. [多端电源树](file:///E:/HomeProject/free-router/free_router/rail_routes.py)在具有独立电感输出、邻近储能电容和明确去耦归属的网络上搜索。先建立去耦支路和电感输出端连接，再把各支路过孔作为内层主干的端点。支持多个电容共享一个指定供电脚。保留锁定、预布线和指定关键网络的保护。
2. 对位于两对差分引脚之间的供电脚，根据相邻脚距和封装中心方向临时预留走线及过孔空间。差分搜索结束后释放占位，按真实铜线重新选孔。1 V 的密脚仅在被原设计允许的 12 个位置使用 7 mil，直至第一枚过孔。其余按 20 mil 或更宽布线。
3. [全板调度](file:///E:/HomeProject/free-router/free_router/route_pairs.py)优先完成普通网络。随后冻结其他网络，单独尝试加宽电源入口。只有在两层铜端面都完整容纳四个焊环、钻孔间距和焊盘避让通过时，才把单孔改为四孔。每层都明确接入各孔中心。仅在电源网内尝试增加短连接，要求所有端点路径均不变长，新增铜线总量不超过该网原树的 10%。
4. [布局重试](file:///E:/HomeProject/free-router/free_router/layout_relief.py)结合差分出口和换层交叉的阻挡证据。只有上一轮卡住的差分对在下一轮找到可用路线，才保留对应的顺序调整。偏移输入中的 DP14 失败可沿 DP17 追溯至 DP19。选择 CTX9 和 CTX10 后保留 DP8 的顺序调整，放弃无效的 DP16 延后策略。测试故意沿 Y 轴偏移 −12 mil，最终位置与原设计仍差 4 mil。
5. [独立复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新读取导出的 731 条非差分端点路径，其中 1 V 有 378 条，3.3 V 有 231 条。逐段追踪细线是否从允许的焊盘到达首孔，核对电容归属、供电换层和并联孔阵列覆盖。路径计算复用单次扫描内相同网络、相同层集合的图，输入与输出图各自独立。

## 读盘结果

| 指标 | 原布局与偏移恢复布局 |
| --- | --- |
| 全板 | 1,380 段铜线、192 枚过孔。190 枚 18/8 mil、2 枚 15/7 mil |
| 显式铜连通 | 不计平面，103 个非地网络各自连续。GND 有 94 个分离铜区，每个均有过孔或通孔接入点 |
| 1 V | 28 个焊盘、16 孔，总铜线 99.12 → 94.01 mm。源端 60 mil，四个 18/8 mil 孔并联，孔距 25 mil。焊环至原铜端面边缘最小余量 3.32 mil |
| 3.3 V | 22 个焊盘、6 孔，总铜线 116.42 → 110.31 mm。主干 8 mil，局部支路 20 mil，电感输出端 50 mil |
| 去耦路径 | 12 条 1 V 最长 4.904 mm，5 条 3.3 V 最长 5.857 mm。各自只经过一次换层，长度计入孔壁 |
| 19 对点对点 | 最大对内差 0.02356 mm。SSRX0 两腿各 36.72060 mm、各两枚孔，避障地孔移动 2 mil |
| HSD0 镜像端 | 表贴端差 0.21749 mm、通孔端差 1.07301 mm，项目限值 1.27 mm |
| 5 条跨电容 TX | 最大对内差 0.00102 mm。24 处回流模型检查通过，未配对换层为 0，中段未耦合长度合计 0 mm |
| 间距 | 差分走线距无关非地孔最近 9.399 mil。100 枚新增或移动孔的孔边间距最小 14.2 mil，规则 11.8 mil |
| 三种冻结导入 | 均无走线或孔距违规。原始及登记接触仍提示 GND、VBUS_5V 未连，铜体接触模式只提示 GND 未连及 4 个走线悬端。两条重布主电源在三种导入中都无未连提示 |

[源端加宽前](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-bus.json)采用单孔和 20 mil 走线。[仅依靠铜面覆盖的四孔版本](file:///E:/HomeProject/free-router/runs/vl822-rails-20261212/audit-post.json)在原始导入中留下 1 V 未连提示。最终显式连接孔心后，该提示消失。另在 Inner3 增加 4.018 mm 铜线，U1.54 到 U1.67 的路径由 17.519 降至 7.220 mm，L2.2 至 U1.67 由 34.44 降至 24.14 mm。仍比保存版的 22.57 mm 长 1.57 mm。

**取舍与边界**　两条电源的总铜线缩短，但部分端点间绕行增加。L2.2 至 U1.11 增加 4.49 mm，3.3 V 两个上拉电阻 RUP4.2 至 RUP5.2 之间增加约 36.88 mm。HSD0 最差对内差仍高于保存版的 0.94662 mm。原板 29 处贴片焊盘与钻孔重叠降至 26 处。供电路径长度与几何宽度只用于布线比较，电流分配、压降、阻抗和板厂孔径能力尚未验证。实际地平面接触仍需立创 EDA 重铺铜和原生 DRC。

## 重现

在仓库根目录运行。省略 `--preserve-pin-widths` 时只选择 101 网。若未启用 `--supply-array 4`，默认使用单孔换层。额外参数只作用于供电入口并联孔数，每条信号分支的换层预算保持不变。

```powershell
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$case = 'runs/rails-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
foreach ($name in 'original','shift') {
    $offset = @()
    if ($name -eq 'shift') { $offset = @('--shift-components','0','-12','CTX9','CTX10') }
    $inputDir = "$case/input-$name"
    $out = "$case/route-$name"
    python -B -m bench.withhold_pairs --work $src --out $inputDir --strip-route-hints --all-routable --preserve-pin-widths @offset
    if ($LASTEXITCODE -ne 0) { throw 'Fixture failed' }
    python -B -m free_router route-pairs --work $inputDir --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $inputDir --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/audit-$name.json"
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
```

本机运行 `python -B -m unittest discover -s tests` 通过 385 项测试。详见[供电回归](file:///E:/HomeProject/free-router/tests/test_rail_routes.py)。没有本机板卡快照时，实板数据回放用例会跳过。
