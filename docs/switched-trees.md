# 从空板到多点差分复核

本文记录保留直通总线原位置的基线。新版本自动比较连接器的内外通道，复现旧行为时在 `route-link --clock --auto-refine` 后加 `--no-port-exchange`。详见[两组差分线联合重布对照](file:///E:/HomeProject/free-router/docs/port-corridor.md)。

`route-link --clock --auto-refine` 从带器件和网表、没有预布线的扁平 DSN 启动。工具先完成正反插 USB、晶振与整板布线，再根据实际 SI 提示决定是否继续优化。输出在新目录，原始工程和在线编辑器保持原样。

## H723 四层板实测

[离线查看 CAN0](file:///E:/HomeProject/free-router/runs/side-taps-20261212/pipeline.html#CAN0_H) · [离线查看 CAN2](file:///E:/HomeProject/free-router/runs/side-taps-20261212/pipeline.html#CAN2_H) · [独立复核记录](file:///E:/HomeProject/free-router/runs/side-taps-20261212/review-pipeline.json) · [各阶段结果](file:///E:/HomeProject/free-router/runs/side-taps-20261212/h-pipeline/report.json)

95.00 × 65.02 mm，58 个网络。三阶段 SI 提示数依次为 10、5、0。下表比较的是最后一步，保留上一步的 USB、晶振、SWCLK、CAN1 和 PT_FCAND 铜线与过孔。离线页可以切换前后版本，查看两腿分别到保护器件、连接器和开关的长度。

| 检查项 | 处理分支前 | 处理分支后 |
| --- | ---: | ---: |
| 原尺寸 Freerouting 未连 / 违规 | 0 / 0 | 0 / 0 |
| 缺少附近回流接入的换层点 | 9 | 0 |
| 差分线上未配对的过孔 | 10 | 0 |
| 全板分层总长差指标，mm | 40.1 | 1.2 |
| CAN0 中段未耦合长度估算，mm | 25.97 | 14.85 |
| CAN2 中段未耦合长度估算，mm | 67.50 | 15.46 |
| 平面线长，mm | 2122.29 | 2172.82 |
| 过孔 | 192 | 199 |

独立复核会重建临界信号、器件变换、协商输入和 SES 残余走线。指定 `--recheck` 后还会用传入的 JAR 重新检查实际铜线、放大机械孔的模型、空板基准与覆铜孤岛。放大模型的四项孔距提示与同一布局未布线基准的针脚组合一致，新增违规为零。

### 分开量每条路径

所有长度单位都是 mm。接触点差使用移除平面捷径后的铜连通图，分别求两腿到对应端点的最短路径再取差。中心线长从驱动器焊盘沿显式线段走到对应焊盘中心。两种读法都只计平面铜长，未加入孔壁或器件内部延时。各端点的换层顺序逐一匹配。

| 信号与目标 | 原接触点差 | 新接触点差 | 新中心线长，正腿 | 两腿换层次数 |
| --- | ---: | ---: | ---: | ---: |
| CAN0 至 D8 | 1.0420 | 0.0135 | 10.7886 | 0 / 0 |
| CAN0 至 J1 | 4.0128 | 0.0135 | 31.6058 | 0 / 0 |
| CAN0 至 U5、U6 | 36.8191 | 0.0125 | 24.4698 | 0 / 0 |
| CAN2 至 D9 | 21.1775 | 0.0109 | 58.1550 | 0 / 0 |
| CAN2 至 J2 | 28.4938 | 0.0016 | 95.7501 | 1 / 1 |
| CAN2 至 U5、U6 | 33.2507 | 0.0180 | 67.1278 | 2 / 2 |

六组的中心线差均小于 0.001 mm。默认的 0.127 mm 是本项目几何筛选值，两种量法都必须达标。多点网络的分层指标按每层两腿总长差的绝对值求和再除以二，包含额外的电阻支路。这里的 1.2 mm 属于全板汇总值。开关支路的比较到封装焊盘为止，实际开关状态及内部传播延时还需电路级验证。

### 自动调整的范围

- [布局与供电关联](file:///E:/HomeProject/free-router/free_router/tree_layout.py)检查原图和上轮布局两种参照。U5 移动 13.35 mm 并旋转 90°，C6 移动 3.77 mm，C25 移动 17.85 mm，R17 和 R18 各移动 3.58 mm，D8 原地旋转 90°。相对原始输入，R18 累计偏移 43.54 mm，U9 偏移 43.65 mm。实验的 44 mm 上限允许较大改动。
- [双线主干](file:///E:/HomeProject/free-router/free_router/side_trees.py)先从网表绑定两组共用开关的差分树。寻路时为密脚封装的原有供电扇出预留空间。再由[分支求解器](file:///E:/HomeProject/free-router/free_router/tree_balance.py)调整分叉点，用两组配对过孔连接开关和错列针排，分别在独立支路上调长。CAN2 至 J2 的正腿增加约 14.39 mm 的补偿，主干和电阻分支保持原长。
- [回流接入](file:///E:/HomeProject/free-router/free_router/tree_feeds.py)在普通网重布前预留 C16、C25 到参考面的引线和过孔。重布后重新追踪四个信号孔至两个参考面共八条路径。每条电容焊盘引线长 40 mil，最远的信号孔到接入孔为 147.64 mil，筛选上限 150 mil。
- [普通网络过孔调整](file:///E:/HomeProject/free-router/free_router/junction_relief.py)只处理阻挡已固定信号的普通网络。对 `DG419_EN` 的三臂过孔沿 X 方向移动 1 mil，沿 Y 方向移动 −1 mil，重新计算五段相邻走线。随后重新检查孔间距、线间距、连通性和实物尺寸模型。
- [分支复核](file:///E:/HomeProject/free-router/free_router/tree_paths.py)检查开路、环路、多余支路、同网捷径及各端点沿途的过孔次序。位于两腿上的第一个过孔互配，第二个过孔另行配对。每组中心距上限 60 mil。

### 适用范围和仍需检查的项目

当前分支求解针对慢速差分网、两颗共用开关、同面器件、成对错列通孔连接器、供电与地内层、24/12 mil 通孔。能识别网表并不保证板上有可用的针排出口。多点 CAN 的未耦合长度会逐对检查退步。USB 等高速点对点网络沿用自身的检查规则。

C6 和 C25 接入参考面的距离达标，两者到原理图所关联芯片的距离仍偏长。C6 至 U1.84 的焊盘距离约 394 mil，筛选参考值 120 mil。C25 至 U8.2 约 1208 mil，参考值 480 mil。两项较原先均略有缩短。PCB 邻近关系另指向 U5.5 和 U6.5，距离分别为 126 和 368 mil。应结合电容用途核对供电布局。零条 SI 几何提示没有覆盖这些去耦距离、阻抗、串扰、眼图或实板时序。投板前还需在嘉立创 EDA 中重铺铜、检查原生 DRC 和机械配合。

## RC4 AIO 四层板实测

[CAN0 对比](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/rail.html#CAN0_H) · [CAN2 对比](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/rail.html#CAN2_H) · [四个候选的结果](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/rc-rail/report.json) · [独立重放与复核](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/review-rail.json)

95.00 × 65.02 mm，59 个网络全部接通。第一轮 VCORE 在 U1.103 处未接通，工具自动切换布局后完成布线。SI 几何提示数依次为 9、6、0。获选版本有 1,188 段线、214 个过孔。原尺寸 Freerouting 重新打开后，未连和违规均为 0。放大机械孔模型的四项孔距告警与空板基准一致。最小钻孔间距为 15.16 mil，项目要求为 11.8 mil。

### 解决原先的四处限制

[原有预检](file:///E:/HomeProject/free-router/runs/side-taps-20261212/rc-preflight/report.json)发现 C25、C32 同时靠近 U5.5，C13、C8 同时靠近 U6.5，D8 和 U6 的出线方向也不适合第一种布局。[上一版流程](file:///E:/HomeProject/free-router/runs/side-taps-20261212/rc-pipeline/report.json)因此停在总线阶段。新的布局从网表识别开关、保护器件、负载与连接器，沿用原位 C25，按实际焊盘和封装边界推导下列步骤。

1. [器件布局](file:///E:/HomeProject/free-router/free_router/tree_cluster.py)让两颗开关从上下两侧面对保护器件，用邻近焊盘距离筛掉退步的布局。D8、D9 分别位移 13.48、0.64 mm，U5、U6 分别位移 11.42、11.32 mm，R19、C8、C22 分别位移 4.82、4.21、6.13 mm。所有阶段累计位移最大的是 R17，17.87 mm，在 18 mm 上限内。
2. [联合寻路](file:///E:/HomeProject/free-router/free_router/tree_channels.py)为电阻排下方和连接器侧方分别计算通道。搜索中用的临时边界和入口焊盘不写入成品。两组保护器件和开关都走顶层，两组连接器均由每腿一个过孔接到底层。四个信号孔共用 C25 的两处参考面接入。两端各有 40 mil 的引线，八次复查中最大接入半径为 117.42 mil，筛选上限 150 mil。C25 是 10 µF 储能电容，实际回流阻抗尚未实测。
3. [分支补长](file:///E:/HomeProject/free-router/free_router/tree_paths.py)记录每段线通往哪些焊盘。先在三个目标共用的主干上补长，再分别选择仅影响开关或仅影响连接器的分支。CAN2 至连接器的正腿用三处折线补偿 11.32 mm。独立复核还会检查电阻支路是否悬空、两腿的换层顺序及同网捷径。
4. [联合拆线](file:///E:/HomeProject/free-router/free_router/reseed.py)复核原有铜线能否继续使用。若普通信号的残余线端仅以边缘接触焊盘，中心线落在焊盘外，且没有过孔或其余走线接续，释放该网重新寻路。这消除了 BOOT0 的悬空端。USB、晶振、SWCLK、CAN1 和 PT_FCAND 的 11 条受保护网络保持不变。

| 项目 | 总线阶段 | 分支优化后 |
| --- | ---: | ---: |
| 全板回流缺口 / 未配对过孔 | 8 / 10 | 0 / 0 |
| CAN0 中段未耦合估算，mm | 55.25 | 7.46 |
| CAN2 中段未耦合估算，mm | 42.35 | 12.76 |
| 分层总长差汇总，mm | 18.00 | 1.50 |
| 全板过孔 | 223 | 214 |
| 平面总线长，mm | 2654.88 | 2643.83 |

| 目标端点 | 原接触点差，mm | 新接触点差，mm | 新中心线差，mm | 换层次数 |
| --- | ---: | ---: | ---: | ---: |
| CAN0 至 D8 | 17.12814 | <0.00001 | <0.00001 | 0 / 0 |
| CAN0 至 J1 | 5.89836 | <0.00001 | <0.00001 | 1 / 1 |
| CAN0 至 U5、U6 | 3.32836 | <0.00001 | <0.00001 | 0 / 0 |
| CAN2 至 D9 | 3.41418 | 0.01561 | <0.00001 | 0 / 0 |
| CAN2 至 J2 | 9.25277 | 0.01561 | <0.00001 | 1 / 1 |
| CAN2 至 U5、U6 | 1.60776 | 0.04101 | 0.02540 | 0 / 0 |

两种路径读法均通过 0.127 mm 的几何限值。沿同层经过过孔节点时，换层次数仍为零。表中小于 0.00001 mm 的差值反映计算和导出精度。该精度不代表实际制板公差。

### 供电路径的取舍

识别到两颗开关共用一条非平面电源网、且该网只有一颗可移动的大容量电容时，工具会额外计算开关侧面的可用空间。布局预算至少为两套时比较两套候选，每套都尝试保留普通网络的有效分段或整网拆线。先通过连通、DRC 和信号检查，按 SI 指标排序，再比较两路供电铜线的最大值与合计值，最后比较过孔数和总线长。按实布铜线测量，移除虚拟平面捷径，未计孔壁。

| C22 布局 | 拆线策略 | 较长一路，mm | 两路合计，mm | 过孔 | 平面总线长，mm |
| --- | --- | ---: | ---: | ---: | ---: |
| 原位 | 保留有效分段 | 25.32 | 36.56 | 217 | 2667.09 |
| 原位 | 整网重布 | 24.82 | 35.89 | 212 | 2636.33 |
| 移动 | 保留有效分段 | 20.73 | 27.48 | 217 | 2649.46 |
| 移动 | 整网重布，获选 | 19.81 | 26.35 | 214 | 2643.83 |

相对总线阶段，U5.4 至 C22.1 的路径从 7.97 增至 19.81 mm，U6.4 至 C22.1 从 21.16 降至 6.54 mm。两颗开关到 3.3 V 平面首个孔的铜长分别为 1.25 和 1.40 mm。对比页的「开关供电复核」列出每个焊盘的变化和备选方案。

**仍有五项供电直线距离高于筛选参考值。** PCB 邻近关系与原理图同页邻近关系分开记录，电容用途尚需结合电路确认。C25 保持原位，前后读数的微小差异来自 DSN 焊盘坐标精度。

| 关联依据 | 检查对象 | 原距离，mil | 新距离，mil | 参考值，mil |
| --- | --- | ---: | ---: | ---: |
| PCB 邻近 | U5.5 最近电容从 C25 变为 C8 | 271 | 270 | 120 |
| PCB 邻近 | U6.5 最近电容从 C25 变为 C32 | 278 | 188 | 120 |
| 原理图邻近 | C8 至 U1.70 | 641 | 483 | 120 |
| 原理图邻近 | C22 至 U7.1 | 1339 | 1100 | 480 |
| 原理图邻近 | C25 至 U8.2 | 628 | 628 | 480 |

上述几何检查未覆盖供电噪声、器件开关状态、差分阻抗和实板时序。实际制板前还需在立创 EDA 重新铺铜并核对原生 DRC。

### 从空板重建与复核

[RC4 空板运行报告](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/supply-pipeline/report.json) · [交互对比页](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/supply-result.html#CAN2_H) · [复核记录](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/review-supply-result.json)

这次从仓库快照连续运行，并另用先前的总线阶段结果独立运行 `refine-trees`。四个候选各比对走线、器件、布局计划、固定铜线及实际尺寸 DSN，20 个文件的 SHA-256 均与对应文件一致。最终候选为 `trees/layout-01-whole`。查看[完整布局与走线目录](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/supply-pipeline/trees/layout-01-whole/)或[实际尺寸锁定铜线 DSN](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/supply-pipeline/trees/layout-01-whole/physical/input.dsn)。完整走线文件的 SHA-256 为 `fa74f4084058a87e9fc412e4e21358da1ad3e3a37a2fc1fe08a0fa409adf4676`。

同一版工具还重跑了 [55 mm 六层 VL822 的 SSRX0](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/vl822.html#DP17)。空板 104 网全通，19 对点对点的最大对内长度差为 0.001018 mm，DP20 分支的最大差为 0.89671 mm。整板走线哈希与[前次联合重排](file:///E:/HomeProject/free-router/docs/pair-exchange.md)一致。[六层板独立复核](file:///E:/HomeProject/free-router/runs/rc-cross-20261212/review-vl822.json)沿用原设计允许的 U1.77 散热焊盘九孔阵列，装配工艺仍待核对。

## 复跑

在项目根目录的 PowerShell 中执行。沿用上轮已核实的 JAR、DSN 预处理器、通孔孔径和钻孔间距。新建的输出目录必须尚不存在。外部依赖和工程快照应保持原位，重放会检查哈希。

新运行可以用仓库自带的 [H723 快照](file:///E:/HomeProject/free-router/bench/fixtures/h723) 或 [RC4 快照](file:///E:/HomeProject/free-router/bench/fixtures/rc4) 替换下方的工程目录。两份快照的板、布局规则、未布线 DSN 和原理图文件均已按 SHA-256 与本轮输入逐一比对。

```powershell
$jar = 'runs/usb3-hub-mini-live-20261211/verified-55-six/p4-lock-bottom-north/guided-layered.jar'
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$work = 'D:/HomeProject/honda-connect-3/hardware/rc4-red-panda-h723/pcb_work'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$run = 'runs/h723-new'
python -B -m free_router route-link --clock --auto-refine --work $work --drill 12 --hole-gap 11.8 --max-move-mm 44 --router $jar --dsn-prep $prep --out $run --layouts 2 --attempts 2 --passes 14 --timeout 110
python -B -m bench.audit_pipeline --routed $run --out "$run-review.json" --view "$run.html" --recheck $jar "$run-recheck"
```

RC4 使用 `--max-move-mm 18 --layouts 3 --attempts 2 --passes 20 --timeout 145`，另选新输出目录。两块板从空板连续运行得到的 `tracks.json` 均与分别运行各阶段的获选铜线 SHA-256 相同。H723 的[整板铜线](file:///E:/HomeProject/free-router/runs/side-taps-20261212/h-pipeline/trees/layout-00-paired/tracks.json)配套[器件位置](file:///E:/HomeProject/free-router/runs/side-taps-20261212/h-pipeline/trees/layout-00-paired/board.json)使用。供求解器检查的[锁定铜线 DSN](file:///E:/HomeProject/free-router/runs/side-taps-20261212/h-pipeline/trees/layout-00-paired/physical/input.dsn)包含完整走线。残余网络的 SES 单独使用会漏掉固定信号和局部修复。

[自动流程](file:///E:/HomeProject/free-router/free_router/link_pipeline.py)按阶段写入 `link`、`buses`、`trees`。某一步已经清除 SI 提示时就停止。上一阶段的完整性、候选目录的输出哈希和最终的输入哈希必须一致。退出码 0 表示已布通且没有 SI 提示，2 表示保留通过物理检查的候选且仍有 SI 提示，1 表示流程没有可接受结果。选择结果见根报告的 `candidate`、`issues`、`si_clear`。校验失败不会把失败候选替换到上一级。

RC4 本轮完整命令如下，沿用上面的 JAR、预处理器和 Java 环境。

```powershell
$run = 'runs/rc4-new'
python -B -m free_router route-link --clock --auto-refine --work bench/fixtures/rc4 --drill 12 --hole-gap 11.8 --max-move-mm 18 --router $jar --dsn-prep $prep --out $run --layouts 3 --attempts 2 --passes 20 --timeout 145
python -B -m bench.audit_pipeline --routed $run --out "$run-review.json" --view "$run.html" --recheck $jar "$run-recheck"
```

已有 [refine-bus 结果](file:///E:/HomeProject/free-router/docs/bus-refinement.md)时可以单独继续。用 `--lock-ref` 锁定位号。位移上限同时针对原始位置与上轮位置，不能放宽上轮限值。

```powershell
python -B -m free_router refine-trees --routed runs/multidrop-20261212/h-ranked --router $jar --dsn-prep $prep --out runs/h723-branch-new
python -B -m bench.audit_trees --routed runs/h723-branch-new --out runs/branch-review.json --view runs/branch.html --recheck $jar runs/branch-check
```
