# 从差分对失败和普通网阻塞联合调整布局

本文为加入回流地孔换位和选择性回退之前的基线。要复现本文的搜索行为，在 `route-pairs` 后加 `--no-stitch-exchange --no-selective-retry`。当前版本也能在横移样本禁止移件时全通，详见[固定布局与自动移件对照](file:///E:/HomeProject/free-router/docs/stitch-exchange.md)。

同一张 55 × 55 mm 六层 VL822，保留原有器件、封装、叠层、规则和开窗，对输入施加不同的器件偏移。每次移除 1469 段线、196 个过孔和路径提示。求解器从焊盘和网表推断串联通道，独立审计另读通道定义。测试中的五路、混合、横移和叠加都指这一张板的派生布局。

## 空板复跑

| 布局与交互图 | 对照 | 开启新策略 | 移动范围 | 独立报告 |
| --- | --- | --- | --- | --- |
| [五路错位](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/view-five.html#placement-DP14) | 限一次停在 DP6，放宽到三次全通 | 1 次，104 网全通 | CTX1/2、7/8、9/10 | [复核](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/review-five.json) |
| [混合错位](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/view-mixed.html#placement-DP19) | 限一次停在 DP6，放宽到三次全通 | 1 次，104 网全通 | 同上，保留上行口电容横向间距 | [复核](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/review-mixed.json) |
| [横移](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/view-repeat-lateral.html#placement-DP19) | 20 个差分任务完成后，普通网 `$1N6372` 仍受阻 | 1 次，104 网全通 | CTX9/10 同移 −24 mil | [复核](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/review-repeat-lateral.json) |
| [叠加错位](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/view-joint.html#placement-DP19) | 开启联合调整，限一次仍停在 `$1N6372` | 2 次，104 网全通 | 三组纵向对齐后，再横移 CTX9/10 | [复核](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/review-joint.json) |

两组错位的求解顺序试验都从 8 次降到 3 次，扣除缓存复用、计入额外预查后，差分搜索日志中的几何检查次数分别从 795118 降至 368660（−53.63%），从 774679 降至 347546（−55.14%）。这项统计只计入 `searches[].checks` 和 `bridge_probes[].checks`，不含普通线、布局筛选、后处理或外部检查的耗时。新旧成功结果在每种布局上各自的 6 个输出文件逐字节相同。横移板按 3 次和 1 次上限复跑也得到相同的 6 个文件。详见[按试验统计与输出 SHA-256](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/evidence.json)。

## 为什么只移动必要的三组

- 固定布局先求解。若全板通过，结束布局搜索。若串联桥的差分对无候选，保留当时的已布线、预留区和 DSN 焊盘位置，在其余错位通道上调用成对迷宫搜索。每个固定布局失败顺序最多预查 16 对，每对最多 6000 次检查，合计不超过 `min(48000, budget)`。达到检查上限的通道记为结果未知。只有该网格搜索自然结束仍无路径，才允许作为追加候选。预查与完整求解分开计数。
- 五路错位中，首个失败的是 DP14。DP6 与 DP19 的预查分别在 468 和 238 次检查后结束，无可用路径。DP3 和 DP9 找到了候选，因此 CTX3 至 CTX6 保持原位。一次提交三个纵向对齐方案，保留原来的横向间距。逐组重试策略仍可用。这里的一次是尝试一套新布局，同一布局内仍可重新安排布线顺序。
- 普通网调整只响应最终失败，读取最后一轮撞到的实际走线或过孔。横移样本中，`$1N6372` 对 DP19 的两根线共记录 314 次碰撞。工具从 DP18 相邻的 USB5 焊盘排推导方向，沿横向将两颗电容的中心与该排中心的偏差从 28.25 降至 4.25 mil。这里统计的是搜索碰撞次数，同一个障碍可以重复出现。
- 叠加样本中，CTX9 和 CTX10 先分别沿 Y 移动 +17 和 −17 mil。第二次调整将两颗电容沿 X 同移 −16.941074 mil，合成位移为 24 mil。求解器把共同移动方向与每颗器件以原位为圆心的允许区域求交。审计器从最终焊盘反推上一步位置，并核对当时的失败网络、位移和预查记录。
- 所有位移都从输入布局一次生成，复查锁定、器件外形、焊盘和铜间距。不同布局之间不共享已布线缓存。失败的布局不导出，保留整板求解和原有验收门槛。加 `--no-bridge-recovery` 可关闭本次策略，`--placement-limit 0` 则关闭全部移件。

## 复核边界

四种布局均完成 19 对点对点网络、带两组端点的 DP20、63 条非差分网络和 GND。包含过孔垂直长度，SSRX0 两腿的差值均低于 0.000001 mm。前三种布局最大点对点差值不超过 0.001018 mm，叠加板最大为 0.02773834 mm，位于 DP18，低于 0.127 mm 限值。四组 DP20 最大差值为 0.896709 mm，限值为 1.27 mm。

前三种布局各 191 孔，叠加板 193 孔。全板 22 个回流检查点均有地孔或接地通孔，最远分别为 49.0 和 55.9 mil。项目限值为 100 mil。若采用探索中的 45 mil 目标，前三种布局各有 5 处超出，叠加板有 7 处，最远点在 DP19。原始、注册焊盘、含器件外形三种冻结导入均为 0 违规、0 未连。1 和 2 mil 两种栅格下均未发现地平面接入缺失。

范围限定在已有可行布局上的同面双焊盘串联 R/C，器件移动仅限平移。预查有预算上限，也可能漏掉可用的其他拓扑。所有结果均为离线测试，尚未回写立创 EDA、重铺铜、运行编辑器原生 DRC 或实测眼图。

交互图中青色显示新位置，橙色虚线显示原位置。可从右侧下拉框切换通道。查看[求解代码](file:///E:/HomeProject/free-router/free_router/bridge_recovery.py)、[独立复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)和[回归测试](file:///E:/HomeProject/free-router/tests/test_bridge_recovery.py)。

## 复跑步骤

在本机仓库根目录的 PowerShell 执行。下列命令直接使用留存的空板输入，运行全板求解、冻结导入检查和独立复核。用相同的输入和新输出目录加上关闭开关，可以重做对照。

```powershell
$case = 'runs/bridges-' + (Get-Date -Format yyyyMMdd-HHmmss)
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$z = "$base/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
foreach ($k in @('five','mixed','lateral','joint')) {
    $fixture = "runs/vl822-batch-20261212/input-$k"
    $out = "$case/route-$k"
    $limit = if ($k -eq 'joint') { 2 } else { 1 }
    python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --placement-limit $limit --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review-$k.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
    python -B -m bench.trial_view --routed $out --review "$case/review-$k.json" --out "$case/view-$k.html"
    if ($LASTEXITCODE -ne 0) { throw 'View failed' }
}
```

原始输入偏移量按 X、Y 列出，单位为 mil。变体生成使用 `bench.withhold_pairs` 的 `--strip-route-hints --all-routable --preserve-pin-widths --preserve-connector-widths --preserve-ground-rules`，每项偏移用 `--shift-components X Y 位号` 传入。

| [输入目录](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/) | CTX1 / CTX2 | CTX3 / CTX4 | CTX5 / CTX6 | CTX7 / CTX8 | CTX9 / CTX10 |
| --- | --- | --- | --- | --- | --- |
| [five](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-five/) | (0,−19) / (0,19) | (−21,0) / (21,0) | (0,−21) / (0,21) | (19,0) / (−19,0) | (0,−23) / (0,15) |
| [mixed](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-mixed/) | (0,−19) / (0,19) | 无 | 无 | (19,0) / (−19,0) | (−13,−17) / (13,17) |
| [lateral](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-lateral/) | 无 | 无 | 无 | 无 | (22,0) / (22,0) |
| [joint](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-joint/) | (0,−19) / (0,19) | 无 | 无 | (19,0) / (−19,0) | (22,−17) / (22,17) |
