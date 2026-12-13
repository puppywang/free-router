# 多层差分对精修与验收

`free-router refine` 在已经布通的整板上重布点对点差分对。它根据 SI 告警或指定的差分对名单安排顺序，尝试多种搜索方式，对通过检查的候选做等长折线调整，然后只替换该对的铜线和过孔。所有结果保存在新的本地目录。

## 使用

输入目录应有 pcb-flow 的板、走线、原始 DSN、floorplan 和可选原理图快照。需要 Python 环境、支持差分联合搜索的 Freerouting 分支和 pcb-flow 的 dsn_prep.py。使用 JAR 时可用环境变量 FREEROUTING_JAVA 指定 JDK。下例在仓库根目录运行，变量指向本机已验证的工具和这个项目的输入。

```powershell
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$dir = 'runs/vl822-tool-limit-20261212'
$work = 'runs/vl822-pair-repair-20261212/final-audit'
$router = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
python -B -m free_router refine --work $work --layer-z "$earlier/p4-3313-z.json" --channels "$dir/channels.json" --router $router --dsn-prep $prep --out "$dir/fresh"
```

要逐项复核保存的搜索结果，可复用本次 7 个搜索目录。命令会重查 DSN、SES、间距明细的哈希和原始进程状态，再对当前板重新评估目标线。复用时应使用相同的工程、坐标系、叠层和器件位置。新输出目录必须事先不存在。

```powershell
$cases = (Get-ChildItem -LiteralPath $dir -Directory -Filter 'gen-*').FullName
python -B -m free_router refine --work $work --layer-z "$earlier/p4-3313-z.json" --channels "$dir/channels.json" --reuse $cases --out "$dir/replay"
```

- `--pair DP5 --pair DP9` 指定顺序。省略时按既有差分告警的未耦合长度降序排列。每对须有唯一名称和明确的 max_skew_mm。多分支网络记录跳过原因。
- `--layer-z` 提供所有铜层中心的高度，单位 mm，按 Top 至 Bottom 严格递增。通孔连接器按顶层焊盘中心作参考，普通过孔按实际使用层跨距计长。
- 可选的 `--channels` 列出经过两端器件的串联通道。每条记录含 name、按物理顺序排列的 positive_nets 和 max_skew_mm。程序沿正负两侧检查串联器件并分别求和，允许设计文件中不同段的 P/N 命名方向相反。未给此文件时只核对单对预算。实例见[五条发送通道](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/channels.json)。
- `--mode` 可重复。默认试 mid 和 fine。planar 与 mid 均用 0.10 mm 网格、0.8 mm 扇出范围，仅 mid 打开联合搜索的中途同步换层。fine 使用 0.075 mm 网格、1.4 mm 扇出范围并开启中途换层。普通回退仍可能产生过孔。默认每次搜索限 20 万次扩展、联合阶段最多 10 秒，整次进程预算 65 秒，另有 bench 的进程回收宽限。
- 优先评估已有结果，再在当前板生成候选。前序改线后搜索失败时，再以初始快照生成候选。每组内比较所有方案，有合格结果即不再启动下一组。每条线始终在当前板上重新检查。
- `--growth` 指单腿几何长度允许增长的比例，默认 0.05。不得增加单腿跨层次数。过孔和通孔引脚按路径顺序及层对逐项匹配，同序过孔间距上限取 60 mil 和 4 倍规则节距的较大者。该距离用于发现明显错位。
- `--slide` 默认 60 mil，设为 0 可关闭。用 3 mil 的步长沿两侧同向平行线移动中间折线，单对最多尝试 1024 个位置，按包含扇出区的总分离长度、移动量和中段分离长度排序，复核靠前的 8 个。两种分离长度都要下降。二次核对单腿端点路径长度，允许的浮点差为 10⁻⁷ mm。
- 返回 0 时写入整板 tracks.json 和 report.json。返回 1 表示没有通过筛选的改善，保留报告和原始试验。查看 pairs 中的 rejected、skipped 和 selected 字段，trials 中的 after 是折线优化前的试验，差分对本身的 after 是最终选中结果。

## 验收范围

用每层独立的铜连通图计算焊盘中心之间的路径，换层只能经过信号过孔或镀通孔引脚。候选须为两端落在焊盘内、过孔中心处有明确节点的无分支直线链。还原每段设计线宽，从现板同直径通孔中唯一确定钻径，重查目标网络的显式铜间距、矩形板框余量、层限制、整板连通及 SI。保留其他网络的全部原始铜。增量间距证据针对原始试验的 DSN 和 SES，折线调整和线宽还原之后还需复核最终整板。

SI 的中段统计使用同层伴线中心线周围的胶囊形区域，半径为两倍规则节距加 4 mil。计算当前线与这些区域及焊盘扇出圆的相交区间，合并后扣除覆盖长度，最后取两条腿的平均值。默认排除焊盘中心 100 mil 内的区域。直线按几何交集计算，SI 单独分析圆弧时仍使用弦近似。这是布线几何筛查，未建模传播延时、实际阻抗或眼图。

当前精修支持矩形板框、直线、圆形通孔、两端器件以及具有共同端点器件的单对。暂未实现盲埋孔、弧线重布或任意形状禁布区的全量复核。导入前需用目标编辑器重新铺铜和运行原生 DRC。

## VL822 六层 55 × 55 mm 第一轮离线对照

后续联合优化已处理 SSRX0 并保存到立创，见[联合搜索及最终回读](file:///E:/HomeProject/free-router/docs/joint.md)。以下数据仅对应先前的单对筛选。

2026-12-12，使用同一份已保存快照和本地 Freerouting 分支。此次精修保持器件、外形、叠层、BOM 及另外 98 个网络的铜不变。下表两列均由区间算法重新计算。

| 网络 | 中段未耦合长度，mm | 位置不配对过孔 | 每条腿信号过孔 | 最终端点长度差，mm |
|---|---:|---:|---:|---:|
| DP5，SSRX1 | 17.470 → 0 | 2 → 0 | 1 → 2 | 0.000253 |
| DP9，USB3 端口 3 发送电容前 | 13.845 → 1.977 | 4 → 0 | 2 → 0 | 0.000754 |
| DP12，HSD3 | 6.063 → 3.217 | 2 → 0 | 1 → 1 | 0.000824 |

- DP5 将每条腿原有的一次过孔换层加一次通孔引脚换层改为两次信号过孔换层。DP9 恢复 6 段线宽至 5.45 mil，等长移动折线后，中段从 2.147 mm 降至 1.977 mm，包含扇出区的分离长度从 5.466 mm 降至 5.296 mm。该对接近 2 mm 几何告警阈值。
- 全板未耦合中段 94.9 → 62.7 mm，分层长度不匹配 44.4 → 34.8 mm，位置不配对过孔 19 → 11，信号完整性告警 9 → 7，全板过孔 202 → 200。25 个需检查的换层位置均未发现回流缺失。独立程序复查 20 对、21 条端点路径及 5 条发送通道均通过，发送通道最大几何长度差 0.03687 mm。
- DP17，SSRX0 的回退路线平面长度差 0.00088 mm，两腿用了 3 和 2 个信号过孔，计入孔壁后的长度差 3.00592 mm。工具拒绝并保留原线。HSD0 的多分支拓扑也保持原状。
- 全部冻结并禁用补线后，Freerouting 对原始和候选 DSN 均报告 47 处未连接，涉及相同的 20 组网络、976 个对象，未涉及本次改动的 6 个网络。间距项从 226 降到 225。按报告中的类型、对象、位置和严重度比对，没有新增项。全部既有诊断的根因尚未查明。独立铜图对两版均为零未连，本次未导入立创或重跑原生 DRC。

可查看[筛选明细](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/accepted/report.json)、[整板候选](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/accepted/tracks.json)、[独立复核汇总](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/accepted/acceptance.json)、[分层路径](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/accepted/layered.json)和[剩余 SI 告警](file:///E:/HomeProject/free-router/runs/vl822-tool-limit-20261212/accepted/si/si.md)。
