# VL822 在固定布局下让出地孔，按实际冲突拆线

以下为单次换孔版本的对照记录。后续版本加入了连续换孔、按试布路径筛选邻网、镜像分支联合评分，见[更新结果与复跑命令](file:///E:/HomeProject/free-router/docs/path-retry.md)。复现本页数字时给下面的布线命令追加 `--stitch-limit 1 --no-path-retry --no-compact-ties`。

55 × 55 mm 六层 VL822。删去 1,469 段导线、196 个孔和原路径提示，在原位置基础上将 CTX9 和 CTX10 分别沿 X 正向平移 22 mil。每次从同一个带焊盘和网表的空板快照出发。网名和位号仅用于说明测试，求解代码按碰撞位置、地孔归属和电气规则选择候选。

## 固定布局为何卡住

原方案的 20 组差分任务都找到路径，普通网 `$1N6372` 的 RDN.1、RUP3.2、RVD.2 却无法同时接通。四次搜索都耗尽 120,000 次检查。额外试的 8 个切向出线点集中在 RUP3.2 附近。[失败时的局部铜线](file:///E:/HomeProject/free-router/runs/negotiation-20261212/prefix-0.json)重放中，RDN.1 按 3.025 和 2 mil 两种步长搜索都没有找到出线孔。按网络汇总碰撞次数时，多条差分线排在前面，单看这种统计很难定位到特定孔位。

工具单独记录每个地孔的实际阻挡次数。DP14 的一颗共用地孔位于 (838.622, 1532.5332) mil，首轮常规搜索命中它 184 次。去掉它后，工具在冲突位置布通三端网络，同时把失去回流的三个换层点分给两个新地孔。后续地孔优化仍然有效。将旧地孔放回原坐标，会与新信号的导线和过孔产生间距冲突。

[固定布局交互图](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-fixed.html#exchange)中青色为三端网络，橙色为 DP14，红色虚线标记原地孔中心，绿色实线标记最终两个回流地孔。内层参考平面未绘制。

## 拆线范围与搜索量

| 横移 22 mil，禁止移件 | [关闭两项策略](file:///E:/HomeProject/free-router/runs/negotiation-20261212/final-control/report.json) | [地孔换位后回退整段](file:///E:/HomeProject/free-router/runs/negotiation-20261212/review-final-suffix.json) | [地孔换位与选择性回退](file:///E:/HomeProject/free-router/runs/negotiation-20261212/review-final-fixed.json) |
| --- | ---: | ---: | ---: |
| 结果 | 三端网络未通 | 104 网全通 | 104 网全通 |
| LED4 失败后拆线 | 未到达 | 26 网 | 12 网 |
| 普通网搜索轮次合计 | — | 71 | 57 |
| 普通网主搜索检查 | — | 742,897 | 574,632 |
| 地孔换位时重试信号的检查 | — | 19,676 | 9,838 |
| 两项检查合计 | — | 762,573 | **584,470** |
| 最终过孔数 | — | 195 | 195 |

几何检查合计下降 23.36%。统计范围是胜出布局上普通信号的主搜索与成功换位记录中的信号寻路，包括后来回退的轮次。不统计未形成换位记录的试探。排除供电、固定平面信号、回流孔搜索、整板优化、物理复核等开销。导出的走线不同，全部重新执行独立检查。

## 求解与回退

- [地孔联合重布](file:///E:/HomeProject/free-router/free_router/stitch_exchange.py)仅尝试工具生成、单一归属、无地线接触、未锁定且被碰撞的地孔。在最靠近受阻网络端点的三个候选中先试单孔，再试双孔。每个方案最多 16,000 次信号搜索检查，整次普通网布线共用最多 48,000 次额外检查，受用户预算限制。预留出线与原有铜线都作为障碍。要求信号实际需要腾出的空间，再恢复回流覆盖并核对孔距。每次成功布线最多保留一次此类交换。每个释放孔最多按两颗新孔预算计算。
- [选择性回退](file:///E:/HomeProject/free-router/free_router/signal_maze.py)在至少还有两轮重试时优先拆除被碰撞的已布普通网，同时重建每个保留阶段的走线、过孔和布线顺序。失败后仍可恢复原先的整段重布。若被拆网络本身带有地孔换位，按前缀整体回退，防止地孔与记录失配。
- [布局比较](file:///E:/HomeProject/free-router/free_router/bridge_recovery.py)在已布通且发生过地孔换位的情况下，尝试用剩余的一次移件机会对齐命中过的串联通道。两种布局均完成整板求解，分别执行差分重布、回流调整等后处理后，比较最终铜线。要求最大串联通道长度差严格下降，同时点对点最大长度差、过孔数和 SI 提示数均不增加。后续仍需通过原有整板验收。
- [独立复核](file:///E:/HomeProject/free-router/bench/audit_stitches.py)重建普通网回退记录，在后处理逆推得到的布局上检查原地孔与信号的实际冲突、替代地孔归属与换层覆盖。[测试](file:///E:/HomeProject/free-router/tests/test_stitch_exchange.py)覆盖锁定、地孔归属、失败回退、预留铜线、分散阻塞和排名。

## 布局可动时的比较

[横移样本](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-lateral/)与[叠加样本](file:///E:/HomeProject/free-router/runs/vl822-batch-20261212/input-joint/)使用同一块板的两种派生布局。叠加样本的 CTX1/2、CTX7/8、CTX9/10 还有纵向偏移。每颗器件相对输入位置的总位移上限为 24 mil。

| 已复核结果 | 移件轮数 | 过孔 | 点对点最大长度差，mm | 最远回流，mil |
| --- | ---: | ---: | ---: | ---: |
| [横移，禁止移件](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-fixed.html#exchange) | 0 | 195 | 0.102259 | 76.5 |
| [横移，允许再比较](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-auto.html#placement-DP19) | 1 | 191 | 0.001018 | 49.0 |
| [叠加，限一轮移件](file:///E:/HomeProject/free-router/runs/negotiation-20261212/focus-route-combined.html#exchange) | 1 | 195 | 0.102259 | 76.5 |
| [叠加，允许再比较](file:///E:/HomeProject/free-router/runs/negotiation-20261212/view-final-joint.html#placement-DP19) | 2 | 193 | 0.027738 | 55.9 |

所有成品候选都接通 104 网。点对点限值 0.127 mm，双端点分支 DP20 的最大差值为 0.896709 mm，分支限值 1.27 mm。SSRX0 两腿各两次换层，计入孔壁的模型差值小于 0.000001 mm。最远回流均在当前 100 mil 限值内，尚有位置超出 45 mil 探索目标。1 和 2 mil 两种栅格下的 GND 接入检查均通过。原始、注册焊盘、含器件外形的三次 Freerouting 冻结导入均无违规和未连。九个散热焊盘孔按原有规则保留。

叠加样本曾在差分重布前比较时因为 197 孔而败给 195 孔方案。等双方完成同样的优化后，横移候选降至 193 孔。保留[早期比较记录](file:///E:/HomeProject/free-router/runs/negotiation-20261212/route-auto-joint/report.json)、[最终比较记录](file:///E:/HomeProject/free-router/runs/negotiation-20261212/final-joint/report.json)与[多组复核数据](file:///E:/HomeProject/free-router/runs/negotiation-20261212/checks.json)。布局比较会额外运行一次完整求解，只有预算允许才会发生。该轮次按碰撞记录定位到的第一个合法横移方案试算。

## 复跑

在仓库根目录用 PowerShell 运行。使用本机安装和已有的未布线快照，输出目录按时间新建。关闭两项新策略的命令预期报告三端网络受阻。

```powershell
$root = 'runs/negotiation-' + (Get-Date -Format yyyyMMdd-HHmmss)
$base = 'runs/vl822-batch-20261212'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$stage = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$stage/p4-lock-bottom-north/guided-layered.jar"
$z = "$stage/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$cases = @(
    @{name='final-control'; input='lateral'; limit=0; flags=@('--no-selective-retry','--no-stitch-exchange')},
    @{name='final-suffix'; input='lateral'; limit=0; flags=@('--no-selective-retry')},
    @{name='final-fixed'; input='lateral'; limit=0},
    @{name='final-auto'; input='lateral'; limit=1},
    @{name='route-combined'; input='joint'; limit=1},
    @{name='final-joint'; input='joint'; limit=2}
)
foreach ($case in $cases) {
    $k = $case.name
    $inputBoard = "$base/input-" + $case.input
    $limit = $case.limit
    $flags = @()
    if ($case.ContainsKey('flags')) { $flags = $case.flags }
    $out = "$root/$k"
    python -B -m free_router route-pairs --work $inputBoard --out $out --reference-gap 9.35 --budget 120000 --placement-limit $limit --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep @flags
    if ($k -eq 'final-control') {
        if ($LASTEXITCODE -ne 1 -or !(Test-Path "$out/report.json")) { throw 'Unexpected control result' }
        $control = Get-Content -Raw -LiteralPath "$out/report.json" | ConvertFrom-Json
        if (!$control.rejected.'Failed to connect ordinary signal $1N6372') { throw 'Different failure' }
        continue
    }
    if ($LASTEXITCODE -ne 0) { throw "Route failed $k" }
    python -B -m bench.audit_pair_trial --source $source --fixture $inputBoard --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$root/review-$k.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw "Audit failed $k" }
    python -B -m bench.trial_view --routed $out --review "$root/review-$k.json" --out "$root/view-$k.html"
    if ($LASTEXITCODE -ne 0) { throw "View failed $k" }
}
```

本轮只做离线求解和几何复核。未变更立创 EDA 在线工程，未重铺铜或运行其原生 DRC，尚未实测眼图、阻抗或电源性能。样本来自一款板，其他拓扑、跨多个独立回流域的替换，以及需要连续多次地孔交换的情况仍需扩展。
