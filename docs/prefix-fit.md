# 差分对两端到每次换层的累计长度差

推荐 [55 × 55 mm 六层 VL822 主方案](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#via-DP6-1)。从无走线、无过孔的输入开始，工具移动 CTX9 和 CTX10 各 24 mil，布通 104 网。在上一阶段输出上联合移动 3 对信号的转角和过孔，端到端长度差保持不变，9 组成对过孔中最大的累计差减小 20.2%。另有 2 条 USB-C 镜像分支单独核算。

[走线和孔位](file:///E:/HomeProject/free-router/runs/cumulative-20261213/auto12/tracks.json) · [路由记录](file:///E:/HomeProject/free-router/runs/cumulative-20261213/auto12/report.json) · [独立复核](file:///E:/HomeProject/free-router/runs/cumulative-20261213/checked-auto12.json) · [逐对指标](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-auto12.json)

## 双端复核

从同一端的 P、N 焊盘起算，沿实际电气路径量到第 k 对过孔，计入此前走过的孔壁，取 P、N 长度差的绝对值。另一端再量一次。表中每一行取该差分对所有换层、两个方向的最大值。端到端匹配的两根线在中途仍可能有明显累计差。此处只计算几何长度，尚未计算不同层的传播速度或眼图。

| 主方案差分对 | 优化前，mm | 优化后，mm | 说明 |
| --- | ---: | ---: | --- |
| [DP6，TX1 电容前段](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#via-DP6-1) | 1.415616 | 1.130048 | 每根缩短 0.384057 mm |
| [DP17，SSRX0](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#via-DP17-2) | 0.777369 | 0.690753 | 分层差仍小于 0.000001 mm |
| [DP8，HSD1](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#DP8) | 0.488369 | 0.414048 | 每根缩短 0.588838 mm |
| [DP12，HSD3](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#DP12) | 0.768055 | 0.768055 | 单次换层 |
| [DP19](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-auto12.html#DP19) | 0.463987 | 0.463987 | 未找到满足约束的改进 |

主方案共改写 140 条线段记录、9 个信号孔位置。总线长从 1973.221617 缩至 1971.275827 mm，1303 段、191 孔。保留 47 组近目标节距的平行线段，逐对投影重叠总长在数值容差内不变。22 处换层中 9 处更靠近回流孔，13 处不变，最远 60.2 mil。19 对点对点路径的换层顺序对称，计入孔壁的端到端最大差为 0.001018 mm。5 条跨电容通道最大差为 0.001018 mm。DP20 镜像分支最差为 0.773128 mm，分支限值为 1.27 mm。

## 同一输入下开关优化的对照

每组从同样的空板独立重跑，核对优化前铜线哈希。五组均为 104 网连通，三种冻结检查均为零未连、零违规。最后两列的间距取差分线到异网非地过孔的边缘距离，排除同一对的过孔。

| 输入和目标 | 最坏累计差，mm | SSRX0 累计差，mm | 缩短，mm | 孔数 | 圆形，mil | 八边形，mil |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [允许移件，12 mil](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-auto12.json) | 1.4156 → 1.1300 | 0.7774 → 0.6908 | 1.946 | 191 | 12.168 | 12.101 |
| [固定布局，12 mil](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-fixed12.json) | 1.4156 → 1.1300 | 0.8282 → 0.6718 | 1.972 | 191 | 12.168 | 11.510 |
| [三组错位，9.35 mil](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-joint935.json) | 1.4160 → 1.1304 | 1.0566 → 0.9407 | 2.035 | 193 | 9.400 | 8.591 |
| [五组错位，9.35 mil](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-five935.json) | 1.4160 → 1.1304 | 1.0566 → 1.0566 | 2.031 | 191 | 9.400 | 8.549 |
| [五组错位，12 mil](file:///E:/HomeProject/free-router/runs/cumulative-20261213/metrics-five12.json) | 1.4160 → 1.1304 | 0.8282 → 0.7008 | 2.217 | 191 | 12.168 | 12.101 |

[五组错位交互图](file:///E:/HomeProject/free-router/runs/cumulative-20261213/compare-five12.html#DP17)中自动移动 CTX1/2、CTX7/8 和 CTX9/10。表中固定布局和两个 9.35 mil 输入仍有八边形间距低于目标的地方。这里保留原对照，以区分两种优化的作用。

## 实现与限制

1. [优化器](file:///E:/HomeProject/free-router/free_router/prefix_fit.py)按真实端点顺序重建两条路径，计算每个可动折点对各处累计长度的影响。保留各层带符号长度差和原有换层顺序，允许两根线等量缩短。每一个方向的累计差都不得变坏，接受每对至少 0.005 mm 的最大值改善。
2. 在[分层优化模型](file:///E:/HomeProject/free-router/free_router/layer_fit.py)上约束转角离另一根线的距离。沿伙伴线段扫过内接八边形，让最近点可沿线段移动。对与标称节距相差至多 0.5 mil、重叠至少 0.01 mil 的平行段锁住节距，逐次加入约束保证投影重叠总长不缩短。主方案共 16 次求解，补入 8 条约束。平行投影是几何指标，阻抗仍需复核。
3. 当前只处理空板重建、有同一地参考、使用两个走线层、至少两次对称过孔换层的点对点对。跳过锁定网络、中段失耦和原累计差低于 0.05 mm 的对。每轴移动范围依次试 24、8 mil，可固定两端各两段。上限为每对 96 个可动点、每板 6 对成功改动、8192 次单纯形迭代预算。布线预算低于 512 时跳过。
4. [反向复核](file:///E:/HomeProject/free-router/bench/audit_prefix_fit.py)从最终铜线还原修改，检查上一阶段哈希、各层带符号差、换层孔归属、平行覆盖、回流、钻孔和通道长度。冻结检查失败时保留可回退的前一阶段。在线工程未更改，嘉立创 EDA 原生重铺铜、DRC 与电气验证待做。
5. [专项测试](file:///E:/HomeProject/free-router/tests/test_prefix_fit.py)含不依赖 VL822 的四层双换层样例。两根线端到端等长、各层也等长，局部累计差从 0.3048 mm 降到数值零。另覆盖交换极性、反向线段、预算及保护网络、移动时覆盖范围和复核记录篡改。

## 本机复跑

在仓库根目录运行。下列命令用上一阶段同输入的归档结果做对照。若需重建对照组，给路由命令添加 `--no-prefix-fit`，使用不同输出目录并单独复核。

```powershell
$root = "runs/prefix-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/transition-fit-20261213'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$name = 'auto12'
$out = "$root/$name"
$review = "$root/checked-$name.json"
$old = "$archive/$name"
$prior = "$archive/checked-$name.json"
python -Bu -m free_router route-pairs --work $fixture --reference-gap 12 --budget 120000 --placement-limit 2 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.compare_signal_trials --layer-z $z --label original --trial $old $prior --label balanced --trial $out $review --out "$root/metrics-$name.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
python -B -m bench.trial_view --routed $out --review $review --compare $old $prior --out "$root/compare-$name.html"
```

固定布局用 `fixed12` 和 `--placement-limit 0`。三组错位用 `joint935`、`input-joint` 和 `--reference-gap 9.35`。五组错位用 `input-five`、名称 `five935` 或 `five12`，对应间距为 9.35 或 12 mil，基线归档分别在 `runs/cumulative-20261213` 的 `five935-base`、`five12-base`，对应复核文件为 `checked-five935-base.json` 和 `checked-five12-base.json`。
