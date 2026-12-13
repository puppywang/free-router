# 55 mm 六层 VL822 自主布线复核

2026-12-12，使用同一组布线前输入。CTX9、CTX10 相对初始参考板向右横移 22 mil。104 个待布网络的铜线和路径提示已移除。全部试验均从空板开始，保留焊盘、器件、供电和叠层约束，过孔外径 18 mil、钻孔 8 mil。工具没有写入这块板的位号、网络名、坐标或历史路径。

## 结果选择

推荐看[自动布局](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-joint12.html#placement-DP19)和[独立复核](file:///E:/HomeProject/free-router/runs/access-20261212/checked-joint12.json)。自动移动 CTX9 和 CTX10 后，最差点对点长度差和串联长度差均降到 0.001018 mm。相对固定布局回查版，最远回流过孔距离增加了 9.7 mil。两版都满足当前项目的回流距离检查，22 个检查点均有回流。

| 同一横移输入 | 线段 | 过孔 | 点对点最大差 mm | 最小圆形边缘间距 mil | 最远回流 mil |
| --- | ---: | ---: | ---: | ---: | ---: |
| [11 mil 自动布局回归](file:///E:/HomeProject/free-router/runs/access-20261212/checked-regress11.json) | 1339 | 190 | 0.001018 | 11.04218 | 50.8 |
| [11.9 mil 固定布局](file:///E:/HomeProject/free-router/runs/access-20261212/checked-retry119.json) | 1297 | 190 | 0.102259 | 11.93500 | 77.8 |
| [12 mil 固定布局，回查前](file:///E:/HomeProject/free-router/runs/access-20261212/checked-verified12.json) | 1313 | 192 | 0.102259 | 12.00253 | 72.3 |
| [12 mil 固定布局，回查后](file:///E:/HomeProject/free-router/runs/access-20261212/checked-refit12.json) | 1310 | 191 | 0.102259 | 12.16819 | 72.3 |
| [12 mil 自动布局](file:///E:/HomeProject/free-router/runs/access-20261212/checked-joint12.json) | 1303 | 191 | 0.001018 | 12.16819 | 82.0 |

[同输入对照](file:///E:/HomeProject/free-router/runs/access-20261212/compare.json)检查原始输入哈希，并逐网比较线段、孔径、方向、层、位置和数量。11 mil 回归与上一轮的 6 个导出文件字节相同。11.9 与 12 mil 得到的拓扑不同，不能按间距门槛推断搜索难度的排序。

表中间距量的是差分走线到异对或其他网络非地过孔外缘的最短欧氏距离。额外的八边形间距按保守包络计算，在线段端点周围可能更小。固定布局回查版的八边形最小值为 11.510 mil，位置是 `$1N5458` 与 SSRX0− 的过孔。自动布局版的八边形最小值为 12.101 mil，位置是 `$1N5458` 与 `$1N6248` 的过孔。自动版满足两种口径的 12 mil 目标。几何余量只描述当前坐标和规则。

## 哪些改动解决了阻塞

1. **先找可用孔位。** [关闭解析孔位搜索](file:///E:/HomeProject/free-router/runs/access-20261212/ablation12/report.json)时，`$1N6372` 连续三轮各用完 120,000 次检查。[失败现场](file:///E:/HomeProject/free-router/runs/access-20261212/blocked-prefix.json)包含预留走线和孔位。[解析搜索](file:///E:/HomeProject/free-router/free_router/track_pockets.py)枚举水平、垂直和 45° 走线的八个有向法线。以各自实际间距、线宽与孔半径偏置三条边界，求等余量中心，再按有限线段复核。每个方向最多保留 12 个不同偏移，每个焊盘最多提交 48 个孔位。候选仍须满足其他铜线、禁布区、焊盘、预留孔、钻孔和出线规则。原始搜索与恢复合计 44,535 次检查。[寻路时的三条约束线](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-verified12.html#pocket)是 SSRX4+、SSRX0− 和 `$1N5412`。该位置的余量仅 0.00253 mil，后续优化可释放它。
2. **为接地恢复预留通路。** [仅加入解析孔位的试验](file:///E:/HomeProject/free-router/runs/access-20261212/fixed12/report.json)推进到 CIPS4.2 后失败。比较[预留时](file:///E:/HomeProject/free-router/runs/access-20261212/ground-CIPS4.2-reserve-65.json)和[最后一轮失败时](file:///E:/HomeProject/free-router/runs/access-20261212/ground-CIPS4.2-complete-130.json)的铜线可定位被封住的出口。[地线恢复](file:///E:/HomeProject/free-router/free_router/ground_repair.py)在副本上先试接地，再用真实路径筛选实际冲突的网络。仅可重布本轮新生成、没有过孔且有两个端点的普通信号，最多两网。锁定网、预布线、供电和差分线保持原状。验证失败则丢弃整次改动。[交互对照](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-refit12.html#ground)只重布 ISET4_A，端点长度从 11.210 增到 11.480 mm，未加信号孔。接地试布 182 次检查，含重布共 1,301 次。
3. **高速对改变后再检查普通信号。** 固定布局下 DP14 与 DP17 联合重布，释放 4 个高速信号过孔。此前迫使 RDN.1 从狭窄位置出线的邻线已改变。[回查](file:///E:/HomeProject/free-router/free_router/pocket_refit.py)只在空板任务中对受影响的首个合格信号尝试两个主干方向，要求更大线孔余量、更少过孔、更短铜线，且每条端点路径和垂直长度都不增长。回查用了 4,055 次检查，[交互图](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-refit12.html#pocket)以红色虚线叠加原孔位和走线。该网从三孔降至两孔，平面铜线缩短 1.948 mm，相对 12 mil 的线孔余量升至 2.348 mil。整板最小值移至 SSRX1− 和 HSD1+ 之间。
4. **在试布阶段拒绝同网意外搭接。** [原先的 11.9 mil 失败记录](file:///E:/HomeProject/free-router/runs/access-20261212/guard119/report.json)在同一布局中重复命中相同的违规树。[信号搜索](file:///E:/HomeProject/free-router/free_router/signal_maze.py)现在会在剩余预算内更换出线孔或主干。11.9 mil 固定布局在 29,794 次检查后通过。12 mil 自动布局把 CTX9 和 CTX10 分别向左移 24 mil，在新的布局上使用了 29,186 次检查，最终选择相邻钻孔外的合法孔位。两种布局都触发了接地恢复。固定布局的解析孔位和回查无需复制到自动布局版。

以上检查数是各阶段的几何碰撞检查计数。解析候选枚举、后处理、导入和整板审计的时间另计。

## 验收范围

[独立检查器](file:///E:/HomeProject/free-router/bench/audit_access.py)重新投影有限走线，核对原先的三条约束、重布前后的端点长度、真实接地冲突、检查预算和允许修改的网络。全板检查从落盘铜线重读拓扑与长度，并对照原始、焊盘配准、含器件外形三份 Freerouting 冻结导入。自动布局版 104 网无未连、悬线、未配对过孔或模型内的中段失耦。19 对点对点和 5 条串联通道均通过原预算。SSRX0 两腿各换层两次，计入过孔后的长度差小于 0.000001 mm。[DP20](file:///E:/HomeProject/free-router/runs/access-20261212/inspect-joint12.html#DP20) 是单独计分的镜像 USB-C 分支，最差路径差 0.773128 mm，项目上限为 1.27 mm。

自动布局版 SSRX0 两腿的模型长度分别是 35.591320122 和 35.591320126 mm。9 处贴片焊盘与钻孔相交全部是规则允许的 U1.77 散热焊盘 3 × 3 孔阵列。地平面按 2 mil 和 1 mil 两档网格复核，均无未接入的检查点。

这是同一板型的离线对照。未回写立创在线工程、重铺铜、运行立创原生 DRC 或实测信号与供电。尚需在其他高密度板型上检验通用性。

## 复跑

在仓库根目录的 PowerShell 运行下列命令。当前版本默认开启解析孔位、接地重布和受影响信号回查。设置 `--no-track-pockets` 可以单独关闭解析候选。设置 `--no-path-retry` 会一并关闭基于试布路径的接地恢复。每次使用新的输出目录，避免覆盖原始记录。试验依赖本机已保存的输入板、规则、叠层和 Freerouting 检查工具。

```powershell
$src='runs/vl822-joint-20261212/junctionverified-audit'
$earlier='runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar="$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep='D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA='D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS='-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'

$root="runs/access-replay-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
$base='runs/vl822-batch-20261212'
$z="$earlier/p4-3313-z.json"
$channels='runs/vl822-tool-limit-20261212/channels.json'
$fixture="$base/input-lateral"
foreach ($k in @('refit12','joint12')) {
    $limit = if ($k -eq 'joint12') { 2 } else { 0 }
    $out="$root/$k"
    python -B -m free_router route-pairs --work $fixture --out $out --reference-gap 12 --budget 120000 --placement-limit $limit --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep
    if ($LASTEXITCODE -ne 0) { throw "Routing failed for $k" }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$root/checked-$k.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw "Audit failed for $k" }
    python -B -m bench.trial_view --routed $out --review "$root/checked-$k.json" --out "$root/inspect-$k.html"
    if ($LASTEXITCODE -ne 0) { throw "View failed for $k" }
}
python -B -m bench.compare_signal_trials --trial "$root/refit12" "$root/checked-refit12.json" --trial "$root/joint12" "$root/checked-joint12.json" --out "$root/compare.json"
```
