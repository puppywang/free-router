# VL822 六层板从空白走线到 104 网接通

本页记录关闭布通后优化的基准结果。新版本在同一输入上自动解决了 DP14 的额外换层，见[差分对联合拆线与回流孔调整](file:///E:/HomeProject/free-router/docs/pair-exchange.md)。

55 × 55 mm 原布局及两种扰动布局均已离线布通。原布局结果含 1,337 段走线、195 个 18/8 mil 通孔。20 对差分、63 条其他非地网络与 1 条地网共同构成 104 网。原始 DSN、端点配准、铜体接触三种冻结导入的未连和违规计数均为零。

| 布局 | 走线段 | 过孔 | 交互图 | 审核证据 |
| --- | ---: | ---: | --- | --- |
| 保持原布局 | 1,337 | 195 | [整板](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/array.html) · [SSRX0](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/array.html#DP17) | [候选工程](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/route-array/) · [搜索记录](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/route-array/report.json) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/review-array.json) |
| CTX9 和 CTX10 沿 Y 偏移 −12 mil | 1,336 | 195 | [整板](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/array-shift.html) | [复核](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/review-array-shift.json) |
| CTX9 和 CTX10 沿 Y 偏移 −24 mil | 1,336 | 194 | [整板](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/array-tight.html) | [复核](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/review-array-tight.json) |

三个用例共用同一套硬件设计，扰动只用于测试对位置变化的容忍度。每个用例均从各自的输入重新寻路，无须再移动器件。原布局为交付候选。保持原有器件和 BOM，未改动立创 EDA 云端工程。

## 测试起点与适用范围

[输入证据](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/input-104/withheld.json)记录了 1,469 段线、196 个孔、132 条预布线、65 个预布孔以及 DSN 中 1,665 条布线记录的移除。输入不含走线和过孔，保留布局、封装、层叠、平面边界和原始开窗、去耦归属、线宽和设计规则。输入中的平面几何来自已设计过的板。尚未验证仅靠原理图和空白板框生成同等结果的能力。

[基准生成器](file:///E:/HomeProject/free-router/bench/withhold_pairs.py)沿用 [103 网试验](file:///E:/HomeProject/free-router/docs/input-routing.md)的引脚与输入连接器线宽授权。新增的 `--preserve-ground-rules` 只提取 21 个加宽接地端的线宽和散热焊盘的孔数，舍弃原孔坐标和走线方向。新板通过 `spec.net_rules` 中对应地网的 `ground_fanout` 字段显式提供 `terminal_widths` 和 `thermal_counts`。本次只处理没有已布铜线、具有至少两个专用内层的地网。普通焊盘禁止压孔。按原设计的预布声明允许 U1.77 裸露焊盘内的 3 × 3 孔阵列，重算间距为 37 mil。该声明未包含制板厂的塞孔、填孔、盖铜或装配工艺确认。

## 自动求解中的关键动作

1. [联合顺序搜索](file:///E:/HomeProject/free-router/free_router/route_pairs.py)发现 DP8 阻碍 DP5 后延后 DP8，复用已通过的前三对。普通信号 LED4 遇阻时自动回退 26 条网络并按新顺序补布。连接器外壳可能有多个同号固定脚，精确端点校准仅更新一一对应的焊盘。
2. [差分跨越](file:///E:/HomeProject/free-router/free_router/paired_channel.py)允许在横向走线提前转弯时，使用距离连接器轴线三个差分节距以内的邻近横段生成候选。候选还须通过两线间距、换层、解耦、长度与回流检查。单对搜索先试放回流孔，整组成形后撤销临时占位，利用已接受的差分走线分组重新选孔。原布局临时试放 14 个，合并后放置 12 个，避免第一对的回流孔封住 SSRX0。
3. [地网出线](file:///E:/HomeProject/free-router/free_router/ground_routes.py)先放散热孔、宽线和连接器地线。电源主干完成后优先保留出口较少的地线，普通信号完成后补齐余下地线。CX2 和 RDN 的接地端共用一个过孔。[普通网络求解](file:///E:/HomeProject/free-router/free_router/signal_maze.py)在原网格失败后，沿现有过孔的最小合法间距向外取整，从候选最少的引脚试接。RDN.1 在标准步长遗漏的狭小区域找到了合法孔位。
4. [电源主干](file:///E:/HomeProject/free-router/free_router/rail_routes.py)按仍需接入的分支数选择先后顺序。若新拐点占用待连接焊盘，优先尝试把该焊盘接入。1 V 整条主干加宽会造成同网捷径或过度绕行，工具改为沿共线段移动换层点约 13 mil，入口的前 3.113 mm 加宽至 60 mil，之后维持 20 mil。四个 18/8 mil 孔组成间距 25 mil 的方阵，两层端部铜面包住完整孔环，最小余量 3.322 mil。与[单孔对照](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/review-clean.json)相比，1,137 条非差分端点路径均未增加长度，差分、串联通道、回流记录不变。并联孔连接增加了 2.694 mm 的铜线总长度。

## 复核结果与取舍

| 项目 | 原布局结果 |
| --- | --- |
| 连通 | 286 组初始待连接点全部消除，未连、悬空各 0 |
| SSRX0 | 两腿各 2 孔，含孔壁长各 35.29268 mm，差值小于 0.00001 mm，比原始保存板每腿短约 1.601 mm |
| 19 对点对点差分 | 换层计数与顺序对称，最大对内差 0.02621 mm，出现在 DP14 |
| 5 条 TX 串联通道 | 最大差 0.02594 mm |
| DP20 镜像 USB 2.0 | 表贴分支差 0.21918 mm，通孔分支差 0.89671 mm，分别低于项目限值 1.27 mm |
| 参考层 | 26 处回流判据全部通过，最远 91.3 mil，模型上限 100 mil。差分线距无关非地孔最小间距 9.399 mil，设定下限 9.35 mil |
| 地网 | 79 个表贴端全部有满足规定宽度的显式路径到孔中心。22 个接地通孔焊盘和 86 个接地过孔在两层参考平面上都到达主铜区，1 mil 和 2 mil 网格结果一致 |
| 钻孔 | 195 个全部复核。孔边至孔边最小 16.20 mil，孔边至通孔焊盘外沿最小 18.47 mil，规则下限 11.8 mil |
| 已知取舍 | DP14 增加一组对称的下穿与返回，相比原始保存板，单腿最长增加 3.3812 mm。后续优化应在保持全通的前提下减少这两次换层 |

[复核器](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新加载导出的走线，核对输入输出摘要、改动范围、差分与串联通道、普通路径、线宽、孔环、间距和三种冻结导入结果。[地网复核](file:///E:/HomeProject/free-router/free_router/ground_review.py)根据实际导出端点逐层重建连接并检查宽度。[平面复核](file:///E:/HomeProject/free-router/free_router/plane_access.py)使用原始开窗及当前异网铜线估计实体铜区，按四邻接检查。原始导入的 Freerouting 对象组还经 [NetGroups](file:///E:/HomeProject/free-router/bench/NetGroups.java) 单独枚举，GND 共 293 个对象，归为一个连通组，包含 X1.2。

旧配准逻辑将 212 个已在网格节点上的端点重新转向理论中心，单独产生 5 条悬空提示。修正后原始与配准 DSN 逐字节相同，原布局修正前后走线摘要一致。两种模式在这个用例中是重复检查。全空白整板启用冻结验收时，任何模式出现任何未连或违规都会拒绝导出。

以上均为离线几何和规则检查。立创 EDA 原生重铺铜与 DRC、制板工艺、阻抗及信号完整性实测、电源压降和温升尚待核实。查看页中的信号层和过孔由导出走线绘制，未绘制重铺后的参考平面。

## 在本机复现

在仓库根目录运行。每次使用新输出目录。三套案例都只把布局和规则提供给布线器，原始走线在外部复核阶段用于比较。

```powershell
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$case = 'runs/plane-replay-' + (Get-Date -Format yyyyMMdd-HHmmss)
foreach ($delta in @(0,-12,-24)) {
    $offset = @()
    if ($delta -ne 0) { $offset = @('--shift-components','0',"$delta",'CTX9','CTX10') }
    $fixture = "$case/input-$delta"
    $out = "$case/route-$delta"
    $review = "$case/review-$delta.json"
    python -B -m bench.withhold_pairs --work $src --out $fixture --strip-route-hints --all-routable --preserve-pin-widths --preserve-connector-widths --preserve-ground-rules @offset
    if ($LASTEXITCODE -ne 0) { throw 'Fixture failed' }
    python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 --pair-exchanges 0 --no-balance-returns --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
    python -B -m bench.trial_view --routed $out --review $review --out "$case/view-$delta.html"
    if ($LASTEXITCODE -ne 0) { throw 'View generation failed' }
}
```

本机全套回归 `python -B -m unittest discover -s tests` 通过 408 项。缺少本地基准文件时，只跳过依赖这些文件的用例。
