# 用完整路径选择要重布的网络，同时优化镜像连接器的两个端点

2026-12-12，55 × 55 mm 六层 VL822。每次从删去全部可布线网络、路径提示和 DSN 原布线的输入重新求解，沿用叠层、线宽、间距、钻孔尺寸、串联通道与换层规则。横移输入把 CTX9、CTX10 分别向右移 22 mil，偏移输入还把 QPE1 移动 (−16, −38) mil。叠加输入包含三组电容的额外错位。三种输入都来自同一块板。

## P0 先试出能走通的路径，再决定拆哪些网

[交互图](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-balanced.html#cut)中，青线是 LED4，橙线是改道后的 LED1，红色虚线是 LED1 原走线，黄圈标出冲突处。两根线在 Inner3 层的 (932.069, 838.846) mil 相交。LED1 平面长度从 16.178 增至 25.588 mm。保留原过孔和逆向寻路均未找到更短的合法替代。

[寻路器](file:///E:/HomeProject/free-router/free_router/signal_maze.py)先在副本中临时移除搜索碰到的普通网。找到路径后，用完整线段、过孔和钻孔间距再检查这些网络，只将确实冲突的网加入重布队列。其余网络连同前缀快照直接复用。重建空间索引时仍保留未布网络的预留出口。若涉及已换位的地孔，则保持原子回退。没有第二次运行刚成功的寻路。

| 横移输入，禁止移件 | [碰撞名单](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-broad.json) | [按路径复查](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-narrow.json) |
| --- | ---: | ---: |
| 重布 / 保留 | 12 / 14 | 1 / 25 |
| 普通信号搜索记录数 | 57 | 46 |
| 首轮检查 | 461,479 | 461,479 |
| 重试检查 | 113,153 | 67,988 |
| 额外地孔换位寻路检查 | 9,838 | 9,838 |
| 最终线段 / 过孔 | 1,341 / 195 | 1,341 / 195 |

[同输入逐网对照](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/compare-lateral.json)显示两版最终布线几何完全相同。重试检查少 39.91%，普通信号主搜索合计少 7.86%。这些计数覆盖胜出方案的普通信号阶段，另列换孔寻路。统计不含前置供电、差分主干、回流覆盖优化、失败布局、最终物理复核等开销。QPE1 [偏移样本](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/compare-offset.json)的重试检查从 113,853 降至 67,988，单独启用按路径复查后铜线几何也完全相同。

[地孔换位](file:///E:/HomeProject/free-router/free_router/stitch_exchange.py)现在允许多次接续。每个前缀同时保留对应的地孔归属。默认最多保留三次，参数 `--stitch-limit` 可选 1 至 8，`--no-stitch-exchange` 关闭。整轮额外信号检查仍以用户预算和 48,000 的较小值为限，每次方案不超过 16,000。失败和回退都消耗额度。已有出线预留时，只试距端点或预留孔三个孔盘直径内的实际碰撞点，并保持预留出线。复核器反向恢复孔位顺序，区分保留、被后续替换和已撤销的记录。

横移固定布局实际只用了一次地孔交换。[合成测试](file:///E:/HomeProject/free-router/tests/test_stitch_exchange.py)在两颗 18/8 mil 地孔卡住两条通路的四层窄板上验证了一次交换上限时第二网失败，两次时均接通。另一个用例在同一位置接替移动先前的补孔，再回退到第一次的位置。尚未在另一款实板上验证连续交换。

## P1 同时衡量两排端点差和主干补长

[连接器搜索](file:///E:/HomeProject/free-router/free_router/branch_route.py)给带表贴和通孔两排触点的镜像连接器增加一组短支路走法。在通孔出口处提前转弯，利用背面空余宽度消化短支路差值。以两腿的有符号差估算表贴端和通孔端的最差偏差，再加所需主干补长作为排序代价。保留原分层相位候选。最终按实际铜线、垂直孔壁、层序、配对孔距、平面总长和耦合检查验收。参数 `--no-compact-ties` 恢复旧扇出与排序。

| 同一横移固定布局 | 表贴端差 mm | 通孔端差 mm | 平面总长差 mm | 主干补长弯数 | HSD0 两腿平面合长 mm | 全板孔数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [原扇出](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-narrow.json) | 0.219177 | 0.896709 | 0.220980 | 1 | 71.7064 | 195 |
| [仅按最差端点排序的实验](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-compact.json) | 0.222783 | 0.722005 | 0.220980 | 6 | 73.2490 | 196 |
| [默认联合评分](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-balanced.html#DP20) | 0.213744 | 0.773128 | 0.215547 | 0 | 71.7118 | 195 |

DP20 端点预算 1.27 mm，编辑器平面总长差预算 0.254 mm。默认方案最差端点差下降 13.78%，分层长度差保持 0.32 mm。与原扇出相比仅 HSD0+ 改线，全板少四段，平面铜长增加 0.00543 mm。只按端点排序的实验取自开发中的版本，保留了输出与独立检查，当前命令行保留了联合评分和旧扇出两种选择。

## P2 自动移件后的整板结果

本表均采用 9.35 mil 间距门槛。加严间距并自动缩步的结果见下文。

| 输入和移件预算 | 线段 | 过孔 | 点对点最大差 mm | 5 条串联通道最大差 mm | 回流检查点 | 最远回流 mil |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [横移，0 轮](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-balanced.json) | 1,337 | 195 | 0.102259 | 0.102259 | 26 | 76.5 |
| [横移，1 轮](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-balanced-auto.json) | 1,333 | 191 | 0.001018 | 0.001018 | 22 | 49.0 |
| [偏移，0 轮](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-balanced-offset.json) | 1,338 | 196 | 0.102259 | 0.102259 | 26 | 81.9 |
| [叠加，2 轮](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-balanced-joint.json) | 1,341 | 193 | 0.027738 | 0.027738 | 22 | 55.9 |

[横移自动布局](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-balanced-auto.html#placement-DP19)将 CTX9 和 CTX10 向左各移 24 mil。[叠加布局](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-balanced-joint.html#DP20)调整 CTX1/2、CTX7/8、CTX9/10，详见[叠加布局对照](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/compare-joint.json)。移件由原有布局搜索决定，本轮验证新的拆线与分支搜索和这套机制共同工作。

四组均重新接通 104 网，19 对点对点、DP20 两组端点和 5 条串联通道通过预算，SSRX0 对内差均小于 0.000001 mm。工具模型内中段未耦合合计 0 mm、回流缺失 0、SI 提示 0，原始、焊盘配准、含器件外形三组 Freerouting 复核均无未连和违规。未回写立创在线工程，未重铺铜或运行原生 DRC，未实测眼图、阻抗或供电性能。

差分线到异网非地过孔的最小边缘间距是 9.399 mil，位于 SSRX0− 与 `$1N5455` 的过孔之间，距指定门槛 9.35 mil 为 0.049 mil。该数字是几何筛选余量。

## 加严参考层避空以后是否值得移件

[布局比较](file:///E:/HomeProject/free-router/free_router/bridge_recovery.py)会优先使用已成功换孔的信号作为移件线索。没有可用换孔线索时，若最大绝对长度差的串联通道已达到该通道预算的 75%，就从已布通的普通信号中，选出搜索时命中该通道铜线次数最多的信号。只允许同一通道内符合约束的一对串联器件横向平移。75% 是启动额外求解的启发式门槛，不改变长度差验收值。它消耗一次尚未使用的移件机会，`--placement-limit 0` 可固定布局。

移件前保留已通过求解的铜线。移件后重新运行整板求解和后处理，要求最大串联通道长度差严格下降，点对点和分支最大差值、孔数及 SI 提示数均不得增加。最终还要通过冻结导入复核。[独立检查](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)对入选的布局重新计算位移、两排中心偏差、触发时的长度差和最终得分。下表以横移输入为基线，改变线孔间距下限与器件移动半径，本表各次均只允许一轮布局比较。

| 下限 mil | 半径 mil | 电容位置 | 实际最小间距 mil | 点对点最大差 mm | 孔数 | 最远回流 mil |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| [9.35](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-smart935.json) | 24 | 移动 | 9.399 | 0.001018 | 191 | 49.0 |
| [9.50](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-gap95.json) | 24 | 移动 | 9.507 | 0.001018 | 191 | 70.1 |
| [10.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-smart100.json) | 24 | 保持 | 10.056 | 0.102259 | 191 | 62.7 |
| [10.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-travel100.json) | 22.0 | 保持 | 10.056 | 0.102259 | 191 | 62.7 |
| [10.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-partial100.json) | 16.0 | 保持 | 10.056 | 0.102259 | 191 | 62.7 |
| [11.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-smart110.json) | 24 | 保持 | 11.042 | 0.102259 | 190 | 61.6 |
| [11.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-travel110.json) | 22.0 | 保持 | 11.042 | 0.102259 | 190 | 61.6 |
| [11.00](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-partial110.json) | 16.0 | 移动 | 11.042 | 0.001018 | 190 | 50.8 |

[同输入间距对照](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/compare-spacing.json)中，10 mil 的三个移动半径都遇到 `$1N6372` 无法接通。11 mil 的 24、22 mil 试放位置都导致 CV7.1 无合法地孔出口。解算器保留原先已布通的布局。只允许移动 16 mil 时，DP18/DP19 这条通道的中心偏差从 28.25 降至 12.25 mil，最终最大串联通道长度差从 0.102259 降到 0.001018 mm，孔数仍为 190。

### 允许自动缩小试放幅度

在移件预算还没用完且试放没有布通时，工具会沿同一方向缩短位移，依序考虑原计划的 2/3、1/3。每次都从同一份父布局重新开始。只有符合移件约束且实际发起整板求解的尝试消耗移件次数。失败记录包含每个位置的位移、各次网络顺序和拒绝原因。复核检查每次失败、位移方向、缩放比例、总位移和次数上限。成功求解后按最终铜线与原方案比较，保留质量较好的一版。该搜索的目标是恢复可行性，不会穷举所有允许位置。

以下测试保持移动半径上限 24 mil、移件预算两次。工具从同一张横移空板出发。各项间距下限由基准测试指定，工具在给定下限内决定走线和移动幅度。

| 间距下限 | 自动尝试 | 最终状态 | 过孔 | 最小间距 mil | 最远回流 mil | 点对点最大差 mm |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| [10 mil](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-adaptive10.json) | 24 → 16 mil | 两次移件均失败，保留全通原位 | 191 | 10.056 | 62.7 | 0.102259 |
| [10.5 mil](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-adaptive105.html#placement-DP19) | 24 → 16 mil | 采用 16 mil，全通 | 194 | 10.672 | 56.6 | 0.001018 |
| [11 mil](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-adaptive11.html#placement-DP19) | 24 → 16 mil | 采用 16 mil，全通 | 190 | 11.042 | 50.8 | 0.001018 |
| [12 mil](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/adaptive12/report.json) | 24 → 16 mil | 原位和两次移件均未接通 `$1N6372` | — | — | — | — |

在 [11 mil 复核结果](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/checked-adaptive11.json)里，原位已经全通，DP18/DP19 串联通道用掉约 80.5% 的差值预算。`$1N6372` 的搜索碰到 DP19 铜线 379 次。第一次移件后 CV7.1 不能正常接地，第二次将 CTX9、CTX10 各向左移动 16 mil。相对原位，最大串联通道差从 0.102259 降至 0.001018 mm，最远回流从 61.6 降至 50.8 mil，过孔维持 190 个。交互图中红色点线框是未布通的试放位置，黄色虚线框是原位，绿色实线框是最终位置。

[自动搜索与指定半径的对照](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/compare-automatic.json)显示，自动缩步和预先将半径限制为 16 mil 所得的 `board.json`、`tracks.json` 分别逐字节相同。共 1,339 段、104 网、22 个回流点，未连、悬空、缺失回流和 SI 提示均为 0。三种 Freerouting 冻结检查均通过。[SSRX0](file:///E:/HomeProject/free-router/runs/multi-pass-20261212/inspect-adaptive11.html#DP17) 两腿计入孔壁各约 35.111802 mm，各两次换层，与无关非地孔的最近间距为 11.105 mil。全板检查了 62,766 个线孔组合，最小间距位于 HSD1− 和 USBPE2 之间。与 9.35 mil 方案相比，少一个过孔，最远回流增加 1.8 mil。

12 mil 试验最后三轮对同一信号各用完 120,000 次普通搜索检查，再各用 9,060 次换孔寻路检查，仍未找到合法分支。这是给定输入、参数和预算下的失败样本。搜索顺序会随间距变化，本轮只测试了表列离散值。

## 复跑与对照

使用仓库根目录下的 PowerShell 和已有的未布线快照。输出为新目录。下列命令保留失败报告以便区分求解失败和物理复核失败。对照工具检查输入和已审计的输出哈希，按网络比较线段和过孔多重集合，忽略记录顺序。

```powershell
$ErrorActionPreference = 'Stop'
$root = 'runs/replay-' + (Get-Date -Format yyyyMMdd-HHmmss)
$base = 'runs/vl822-batch-20261212'
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$z = "$earlier/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
$cases = @(
    @{name='broad'; flags=@('--no-path-retry','--no-compact-ties')},
    @{name='narrow'; flags=@('--no-compact-ties')},
    @{name='balanced'},
    @{name='balanced-auto'; limit=1},
    @{name='balanced-offset'; fixture='runs/multi-pass-20261212/input-x-offset'},
    @{name='balanced-joint'; fixture="$base/input-joint"; limit=2},
    @{name='gap95'; limit=1; gap=9.5},
    @{name='smart100'; limit=1; gap=10},
    @{name='smart110'; limit=1; gap=11},
    @{name='travel100'; limit=1; gap=10; radius=22},
    @{name='travel110'; limit=1; gap=11; radius=22},
    @{name='partial100'; limit=1; gap=10; radius=16},
    @{name='partial110'; limit=1; gap=11; radius=16},
    @{name='adaptive10'; limit=2; gap=10},
    @{name='adaptive105'; limit=2; gap=10.5},
    @{name='adaptive11'; limit=2; gap=11},
    @{name='adaptive12'; limit=2; gap=12}
)
foreach ($case in $cases) {
    $k = $case.name
    $out = "$root/$k"
    $limit = [int]$case.limit
    $fixture = "$base/input-lateral"
    $radius = 24
    if ($case.radius) { $radius = $case.radius }
    $gap = 9.35
    $flags = @()
    if ($case.fixture) { $fixture = $case.fixture }
    if ($case.gap) { $gap = $case.gap }
    if ($case.flags) { $flags = $case.flags }
    python -B -m free_router route-pairs --work $fixture --out $out --budget 120000 --backtracks 0 --relief-limit 5 --placement-limit $limit --move-radius $radius --reference-gap $gap --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep @flags
    if ($LASTEXITCODE -ne 0) {
        if (!$case.gap -or !(Test-Path "$out/report.json")) { throw "Route failed $k" }
        Write-Warning "Check $out/report.json"
        continue
    }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$root/checked-$k.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw "Audit failed $k" }
    python -B -m bench.trial_view --routed $out --review "$root/checked-$k.json" --out "$root/inspect-$k.html"
    if ($LASTEXITCODE -ne 0) { throw "View failed $k" }
}
python -B -m bench.compare_signal_trials --trial "$root/broad" "$root/checked-broad.json" --trial "$root/narrow" "$root/checked-narrow.json" --trial "$root/balanced" "$root/checked-balanced.json" --trial "$root/balanced-auto" "$root/checked-balanced-auto.json" --out "$root/comparison.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
```
