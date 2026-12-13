# 在整板上检查差分线与异网过孔的间距

这里记录早期的整板重试策略。新版加入[联合局部调整和失败恢复](file:///E:/HomeProject/free-router/docs/joint-reference-fit.md)，下方命令已用 `--no-reference-fit` 关闭这两项以便复现旧版。12 mil 是这次 VL822 的试验目标，其他板请根据实际叠层和工艺设置。工具先沿用原有寻路方式。整板通过八边形间距检查就直接保留。存在缺口或首轮无解时，从同一份原始输入收紧约束再布一次。参考网络、间距目标和其余预算参数都保留。

[VL822 自动布局主方案](file:///E:/HomeProject/free-router/runs/adaptive-20261213/inspect-auto12.html#envelope) · [固定布局重试](file:///E:/HomeProject/free-router/runs/adaptive-20261213/inspect-fixed12.html#envelope) · [五组错位重试](file:///E:/HomeProject/free-router/runs/adaptive-20261213/inspect-five935.html#envelope) · [主方案铜线](file:///E:/HomeProject/free-router/runs/adaptive-20261213/auto12/tracks.json) · [主方案独立复核](file:///E:/HomeProject/free-router/runs/adaptive-20261213/checked-auto12.json)

## 同一张板上两种距离的区别

两种测量都从差分线到异网非地过孔，排除同一差分对内的孔。圆形距离用过孔中心到线段的最近欧氏距离，减去过孔焊盘半径和半线宽。八边形距离沿水平、垂直、45° 方向及导入线段的法向检查投影，按八边形的支撑距离归一，再扣除半径和半线宽。它在折角附近可能更保守。交互图里的黄色虚线是过孔中心向外扩大目标间距和半线宽后的边界，青色线表示最近走线的中心线。

例如，首轮固定布局按圆形测得最小值 12.168 mil，按八边形只剩 11.510 mil。SSRX0− 的过孔靠近 TX0 电容前段的底层线。两种检查各自的全板最小值可能落在不同网络。该目标属于此试验附加的间距要求，和三种冻结导入检查分别计数。

## 空板试验

五组均为 55 × 55 mm 六层 VL822，输入清空了 104 个网络的走线和过孔。每组的常规模式与全程严格模式都独立运行，并对原始导入、端点配准和铜体接触三种冻结结果逐一检查。结果均为零未连、零违规。下表的间距单位为 mil，括号内为该行的试验目标。其中四组另从空板执行了自适应流程，三组错位的样例用两份独立输出回放选择逻辑。

| 布局与间距目标 | 常规模式最小值 | 全程严格最小值 | 严格模式总线长变化 | 自适应流程 |
| --- | ---: | ---: | ---: | --- |
| [允许移件（12）](file:///E:/HomeProject/free-router/runs/adaptive-20261213/metrics-auto12.json) | 12.101 | 12.101 | +2.362 mm | 自动复跑，保留首轮 |
| [固定布局（12）](file:///E:/HomeProject/free-router/runs/adaptive-20261213/metrics-fixed12.json) | 11.510 | 12.003 | +4.341 mm | 自动复跑，触发重布 |
| [三组错位（9.35）](file:///E:/HomeProject/free-router/runs/envelope-20261213/metrics-joint935.json) | 8.591 | 9.399 | +0.034 mm | 回放两份铜线，触发重布 |
| [五组错位（9.35）](file:///E:/HomeProject/free-router/runs/adaptive-20261213/metrics-five935.json) | 8.549 | 9.405 | +0.035 mm | 自动复跑，触发重布 |
| [五组错位（12）](file:///E:/HomeProject/free-router/runs/adaptive-20261213/metrics-five12.json) | 12.101 | 12.101 | +2.362 mm | 自动复跑，保留首轮 |

主方案保留了[累计差优化结果](file:///E:/HomeProject/free-router/docs/prefix-fit.md)。全板 1303 段、191 孔、总线长 1971.276 mm，最远回流距离 60.2 mil。SSRX0 从两端量到对应换层点，最大累计长度差 0.690753 mm。19 对点对点换层对称，计入孔壁的最大端到端长度差为 0.001018 mm。DP20 的镜像分支单列，最大差 0.773128 mm。

[固定布局](file:///E:/HomeProject/free-router/runs/adaptive-20261213/checked-fixed12.json)的间距比目标只多 0.002534 mil，最远回流距离从 63.9 增至 72.1 mil，孔数从 191 增至 196，SSRX0 最大累计差从 0.6718 增至 0.9947 mm。主方案的余量和回流距离均更好。严格模式以满足间距为硬条件，可能改变局部长度和回流，现阶段没有在多个合格方案之间搜索全局最优解。

## 实现

- [间距索引](file:///E:/HomeProject/free-router/free_router/spacing.py)在插入差分线或过孔时对同一限制做双向检查，不给同一差分对或地孔增加这项限制。常规模式保留各路由阶段原有测距方式。用 `--octagonal-reference` 可从开始就采用更保守的线孔包络。
- [重试与回退](file:///E:/HomeProject/free-router/free_router/route_pairs.py)逐一核对完整输出和可用于回退的候选，覆盖保持不动的铜线。需要重试时清空首轮回退列表。第二轮使用相同参数，所以自适应模式最多消耗两轮搜索预算。若无合格结果，拒绝输出候选铜线。原有的冻结检查仍独立执行。
- [独立复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)枚举最终铜线的全部相关线孔组合，检查重试次数、触发条件和全板最小间距。[交互图](file:///E:/HomeProject/free-router/bench/trial_view.py)再次计算最小值，核对层、网络和坐标后才绘制。打开 HTML 的 `#envelope` 锚点可直接定位。
- [专项测试](file:///E:/HomeProject/free-router/tests/test_reference_policy.py)包含真实小板、隔离两次求解、冻结回退、无解、篡改实测记录及五份实板结果回放。两块四层板另作[间距临界值测试](file:///E:/HomeProject/free-router/runs/envelope-20261213/other-boards.json)，复用原有 H723 与 RC4 AIO 的已布铜线。H723 的 10,530 个组合中最小值为 7.043281 mil，RC4 AIO 的 9,636 个组合中最小值为 8.150539 mil。目标设为各自实测值及其下方 0.001 mil 时通过，设为实测值上方 0.001 mil 时均检出冲突。这两块板只复核了既有输出。
- 全部结果来自离线检查。工程未写回在线编辑器，原生重铺铜与 DRC、真实叠层阻抗和时域信号完整性有待验证。几何检查的余量只适用于当前模型。

## 本机复跑

从仓库根目录运行。示例以常规模式归档为对照。表中完整对照还包括 `runs/envelope-20261213` 中的全程严格结果。

```powershell
$root = "runs/reference-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/cumulative-20261213'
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
python -Bu -m free_router route-pairs --work $fixture --reference-gap 12 --adaptive-reference --no-reference-fit --budget 120000 --placement-limit 2 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.compare_signal_trials --layer-z $z --label normal --trial $old $prior --label adaptive --trial $out $review --out "$root/metrics-$name.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
python -B -m bench.trial_view --routed $out --review $review --out "$root/inspect-$name.html"
```

固定布局改用 `fixed12` 和 `--placement-limit 0`。五组错位改用 `input-five` 和 `five12`，或用 `five935` 并把间距改为 9.35 mil。三组错位用 `joint935`、`input-joint` 和 9.35 mil。复跑全程严格模式时，将 `--adaptive-reference` 换成 `--octagonal-reference`。每次运行使用新的输出目录。
