# 55 mm 六层 VL822 的 100 网自动重布

后续的[102 网复核](file:///E:/HomeProject/free-router/docs/rail-routing.md)增加了两条主电源。本篇记录原 100 网基线，复现实验时使用当时的网络清单。算法更新后结果可能变化。

**两份离线输入各有 131 组待连接点。两次重布后，铜连通图均为 0 组开路、0 个悬空铜岛。** [原布局复核](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/audit-checked-auto.json)和[电容偏移布局复核](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/audit-checked-moved.json)均从磁盘重新读取铜线。原始在线 PCB 保持原样。

## 试验范围

[自动选网](file:///E:/HomeProject/free-router/bench/withhold_pairs.py)在[保存版快照](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit)的分离副本上按拓扑和规则选网，无需指定 VL822 的位号、网名或布线顺序。104 条有显式走线的网络中选中 100 条。两次都删除 1,089 段铜线、78 枚过孔、36 条预布线和 14 个过孔提示，同时清除 DSN 中全部 1,665 项重复布线记录。原有板框、叠层、器件、规则和参考平面信息保留。[输入哈希和删除清单](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/input-auto/withheld.json)记录了来源。

| 目标 | 数量 | 求解方法 |
| --- | ---: | --- |
| 差分网络 | 40 | 19 对点对点和 1 对镜像分支，联合搜索双线和过孔，核对换层和端点长度 |
| 普通信号 | 44 | 密集引脚预留出口，统一分配扇出，整板接通后联合缩短被阻挡的局部支路 |
| 晶振和电源局部网络 | 12 | 2 条晶振支路、2 条开关节点、8 条反馈或自举等连接。限定同一面，全部零过孔 |
| 端口供电 | 4 | 识别单个开关器件、通孔端口和两个对地电容。每路按 30 mil 重新生成 |

保留 GND、VBUS_5V、VCC_1V、VCC_3V3 四条主网的原有布线，允许通过回流与间距检查的局部地孔调整。这个试验衡量的是已有布局和参考平面条件下的无人重布能力。四条主网的多端供电树、焊盘处变宽与收窄、铺铜连通仍需单独求解。

## 可复用的改动

- [密集扇出](file:///E:/HomeProject/free-router/free_router/signal_maze.py)先检查同排的差分脚和普通脚，求出不冲突的出口给差分搜索避让。普通网络开始前释放临时占位，重新搜索真实铜线。候选过孔来自编辑器规则，用户显式限定孔径时不自动缩孔。
- [局部联合重排](file:///E:/HomeProject/free-router/free_router/tree_exchange.py)识别同面支路超过直接距离两倍、折线被一条其他可改走线阻碍的情形。仅对本批三端普通信号尝试联合替换。先接局部两端，再接保留出口并重布阻挡网。两网各自的过孔数和铜线总长不得增加，端点路径和必须下降，单条路径增长受限。预算耗尽或复核失败时保留原解。
- [单面电路](file:///E:/HomeProject/free-router/free_router/planar_routes.py)检查晶振两端是否连接同一主控，负载电容是否接地。开关节点先连接驱动器与电感，再接支路。[端口供电](file:///E:/HomeProject/free-router/free_router/feed_routes.py)在差分走线之后搜索 12 种端点顺序，评分计入总铜长、主路径、较长的电容到端口路径和每孔 0.5 mm 的搜索代价。该代价只用于排序。
- [布局协同](file:///E:/HomeProject/free-router/free_router/layout_relief.py)先看焊盘直接冲突，再看已布铜线造成的间接阻挡，轮流试不同的器件组。移动后从更新的封装和 DSN 引脚位置重新布线。仅保留与本次移件无关的顺序调整。
- [间距检查](file:///E:/HomeProject/free-router/free_router/spacing.py)加入圆形通孔盘旁折线的八边形包络约束。[独立读盘](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)核对非差分网络的 122 条端点路径、层、宽度、供电支路与铜线哈希。读盘与求解共享几何库，另有三种 Freerouting 冻结导入对照。

## 两种布局的读盘结果

| 指标 | 原布局及偏移恢复布局 |
| --- | --- |
| 总铜线与过孔 | 1,385 段，193 孔，其中 187 枚 18/8 mil、6 枚 15/7 mil |
| SSRX0 | 两腿各 36.72060 mm，各两枚过孔。避障地孔平移 2 mil |
| 19 对点对点 | 计入孔壁后的最大对内差 0.02356 mm |
| HSD0 镜像端 | 表贴端差 0.21749 mm，通孔端差 1.07301 mm，项目上限 1.27 mm。平面总长差 0.22098 mm，编辑器限值 0.254 mm |
| 跨电容 TX | 5 条通道的最大对内差 0.00102 mm |
| 回流和耦合 | 24 处回流模型检查通过，未配对换层 0，模型未耦合中段合计 0 mm |
| 差分走线至无关非地孔 | 最近 9.399 mil，目标 9.35 mil |
| 77 个新增或移动孔 | 最近孔边距 14.078 mil，规则 11.8 mil。钻孔至通孔盘铜边最近 21.526 mil |

[原布局求解记录](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/route-checked-auto/report.json)中未移动器件。[偏移输入](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/input-moved/withheld.json)将 CTX9、CTX10 沿 Y 轴移动 −12 mil。[偏移求解记录](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/route-checked-moved/report.json)中三次固定布局尝试分别停在 DP14、DP5、DP20。最后一次搜索追溯到 DP19 影响 DP17 的出口，DP17 又阻碍 DP20。第一次移件就选中这两个电容并沿 Y 轴移动 +8 mil，最终仍与原布局相差 4 mil。

[联合重排前](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/audit-auto.json)的 USBPE1 局部支路从 QPE1.1 绕行至 RGPE1.1，长 13.338 mm。工具找到 USBOC1 的阻挡铜线并同时重排两个网络，局部支路降至 3.141 mm。两条网络合计少用 4.739 mm 铜线和 2 枚过孔，六条端点路径均短于保存版。

## 显式铜接触与重复验证

[显式铜图](file:///E:/HomeProject/free-router/free_router/explicit_graph.py)按实际铜形状相交建立连接，不引入理想平面节点，也不按相同焊盘编号自动合并分开的接点。普通走线只能在同层接触。过孔和同一通孔焊盘的各层盘面可以跨层相连。模型采用 DSN 铜盘包络，未做钻孔扣除与铺铜重建。

- 100 条重布目标各形成一个连续铜区。导出阶段发现目标分裂会拒绝候选。
- 保留的三条主电源网各自连续。VBUS_5V 含 29 个焊盘、93 段铜线和 9 个孔。VCC_1V 为 28、102、16，VCC_3V3 为 22、72、8。三者的铜线和过孔均与保存版一致。
- 不计地平面时，GND 分为 94 个铜区，其中 85 个包含焊盘，另 9 个仅有过孔。每个铜区都至少含一个过孔或通孔焊盘。重铺前这些孔与实际地平面之间的接触仍待验证。
- [复跑比对](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/verification.json)逐个输入核对两轮求解的走线文件 SHA-256 和器件位移，并复核端点路径、孔数变化和冻结检查结果。

## 取舍和验收边界

| 第四路供电路径 | 保存版 | [只优化主路径的候选](file:///E:/HomeProject/free-router/runs/vl822-outer-20261212/audit-retap.json) | 最终重布 |
| --- | ---: | ---: | ---: |
| PSW4.1 到 USB4.1 | 30.68 mm | 21.53 mm | 21.97 mm |
| C7.1 到 USB4.1 | 40.79 mm | 43.71 mm | 36.48 mm |
| C8.2 到 USB4.1 | 24.56 mm | 25.52 mm | 28.54 mm |

两路 SW 按项目规则统一使用 20 mil，保存版为 24 mil 主线和 16 mil 支路。反馈和自举分别采用 5、10 mil，保存版部分对应走线为 6、12 mil。以上是几何比较，电流承载、压降、环路面积和实物晶振起振余量没有实测。

HSD0 通孔端差由保存版的 0.94662 mm 增至 1.07301 mm，两条连接器短支线各增长 1.85、4.76 mm。虽然仍在项目限值内，现有改板验收会因端点差、支线增长等拒绝它。DP8 单腿最长增加 1.063 mm。PORT_EN1_N 两条端点路径各增加约 4 mm。当前结果用于检验从空线恢复的能力，保留原在线设计。

三种冻结报告均没有线距或孔距违规。原始导入仍报告 4 组电源与地未连接、26 个走线悬端和 5 个过孔悬端。登记接触后为 4 组、19 个走线悬端和 5 个过孔悬端。按铜体接触导入后为 GND、VCC_1V、VCC_3V3 三组和 19 个走线悬端。本批重布未新增目标悬端。原板还保留 29 处贴片盘与钻孔重叠。仍需在立创 EDA 重铺铜、执行原生 DRC、核对阻抗与 15/7 mil 孔的板厂能力。

## 重现

在仓库根目录执行。使用本机存档的叠层、冻结检查程序和单线程 Java 环境。求解器自行推断跨电容通道，单独复核时读入已有通道表。测试副本会剔除预布线提示，日常直接运行 `route-pairs` 仍保留预布线保护。

```powershell
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$out = 'runs/outer-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
foreach ($test in 'auto','moved') {
    $offset = @()
    if ($test -eq 'moved') { $offset = @('--shift-components','0','-12','CTX9','CTX10') }
    $inputDir = "$out/input-$test"
    $result = "$out/route-checked-$test"
    $nets = (Get-Content -Raw 'runs/vl822-outer-20261212/input-auto/withheld.json' | ConvertFrom-Json).nets
    python -B -m bench.withhold_pairs --work $source --out $inputDir --strip-route-hints --nets $nets @offset
    if ($LASTEXITCODE -ne 0) { throw 'Fixture failed' }
    python -B -m free_router route-pairs --work $inputDir --layer-z $z --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --check-clearance $jar $prep --out $result
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $source --fixture $inputDir --routed $result --physical "$result/physical" --layer-z $z --channels $channels --out "$out/audit-checked-$test.json"
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
```

本机运行 `python -B -m unittest discover -s tests` 通过 374 项测试。缺少本地板卡快照时，依赖快照的用例会跳过。
