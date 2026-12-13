# 换层点的双向累计长度差

55 × 55 mm 六层 VL822 的最大局部累计差从 **1.130048 降到 0.866568 mm**，下降 **23.3%**。本次保持已布通的 104 个网络、192 个过孔和两根线各自的端到端长度。19 对点对点差分线均保持换层次序对称，另一个分支对 DP20 单独验算。

[换层点交互复核](file:///E:/HomeProject/free-router/runs/phase-20261213/verified.html#DP6) · [SSRX0](file:///E:/HomeProject/free-router/runs/phase-20261213/verified.html#DP17) · [DP12 的几何限制](file:///E:/HomeProject/free-router/runs/phase-20261213/verified.html#DP12) · [输出铜线](file:///E:/HomeProject/free-router/runs/phase-20261213/feedback/tracks.json) · [独立复算](file:///E:/HomeProject/free-router/runs/phase-20261213/refined-audit.json)

## 读数

沿着 P、N 线分别从两端走到同序号的换层点，计入经过的孔壁。两边的累计长度相减取绝对值，在两个方向、全部换层点中取最大值。比如 DP6 在首处换层前，两条线分别长约 11.540 和 12.670 mm，端到端却几乎等长。末段调长可以抵消总差值，但首段的差值仍然存在。

| 对象 | 优化前，mm | 优化后，mm | 平行段增量，mm | 改动线段 |
| --- | ---: | ---: | ---: | ---: |
| DP6 · U1 至 CTX1、CTX2 | 1.130048 | 0.866568 | 0.415927 | 57 |
| DP17 · SSRX0 | 0.671808 | 0.653279 | 0.045703 | 27 |
| DP19 · U1 至 CTX9、CTX10 | 0.653123 | 0.641964 | 0 | 11 |
| DP12 · HSD3 | 0.768055 | 0.768055 | 0 | 0 |
| DP8 · HSD1 | 0.414048 | 0.414048 | 0 | 0 |

表格列出有换层的五对点对点网络，按未舍入数值计算增量。交互图使用蓝、橙两色表示 P、N，绿色标注最近参考孔的中心距，白色虚线显示另一版走线。选中页面下方的约束可放大并以紫色标出相关对象。各层投影叠加，省略实际覆铜。

## 工具如何选择走线

1. 在 [fit-transitions 搜索器](file:///E:/HomeProject/free-router/free_router/transition_balance.py) 中，同一线性模型包含两个极性的折点、换层孔和可移动的回流孔。保留线段方向、两条线各自的总长、端点和换层次序。逐点限制正反方向的累计差，目标是让其中最大的差值下降。
2. 在同层上计算伙伴线覆盖区间的并集。分别检查标称中心距 ±0.5 mil 的平行段、中心距加 0.5 mil 范围的覆盖，以及两倍中心距以内的覆盖。对 P、N 独立检查，任何一项减少均拒收。首轮不能满足覆盖的候选会在下一轮按实际亏损位置重新计算边界变化，针对亏损一侧增加约束。近似导数只用于提案，每次验收均重算实际几何。
3. 只允许移动无焊盘、无显式接线且其他回流路径未依赖的地孔，检查孔环、参考层覆盖和其他网络的回流。锁定网络与预布线保持保护。每轮缩小搜索范围，所有轮次共享迭代预算和相对输入的单轴位移上限。单次改善至少 0.005 mm 才会收录。
4. 同网换层孔旁的 45° 折点按实际铜形检查。仅当圆头与孔环的交叠完全包含在同层直引线内时，才视为原有连接。后续轮次也要保留这项条件。早期试算一度得到 0.852 mm，导出复核发现短引线收缩改变了接触关系。该分支被淘汰，保留的[拒收样本](file:///E:/HomeProject/free-router/runs/phase-20261213/refined/trial/tracks.json)仅供[回归测试](file:///E:/HomeProject/free-router/tests/test_transition_balance.py)使用。现在每次搜索都会比对接触对象。
5. [导出检查](file:///E:/HomeProject/free-router/free_router/transition_check.py)从写出的铜线重建网络、焊盘、过孔、拐角、长度和间距。[独立路径复算](file:///E:/HomeProject/free-router/bench/audit_transition_balance.py)另按线段端点顺序遍历无分支链路，根据焊盘接触和实际层高计算长度。它复用冻结报告、间距与回流验证模块。

## 实验与边界

在 [上一步四轮平行段优化](file:///E:/HomeProject/free-router/docs/parallel-fit.md) 之后执行。第一轮已把 DP6 降至 0.870091 mm。四轮配置下，覆盖反馈额外降低约 0.003523 mm。累计移动 8 个信号孔与 3 个地孔，最大单轴位移 11.921 mil，上限 24 mil。DP19 只移动折点。本步同层标称间距的平行段合计再增加 0.461630 mm。迭代计数 11448，预算 24000。

### 不同起点的四轮对照

| 已布通的输入 | DP6 前 → 后，mm | SSRX0 前 → 后，mm | 信号孔 / 地孔移动数 |
| --- | ---: | ---: | ---: |
| [12.00 mil，191 孔](file:///E:/HomeProject/free-router/runs/phase-20261213/matrix-auto12/report.json) | 1.130048 → 1.115809 | 0.690753 → 0.651138 | 7 / 0 |
| [12.40 mil，192 孔](file:///E:/HomeProject/free-router/runs/phase-20261213/matrix-joint12.4/report.json) | 1.130048 → 1.115809 | 0.671808 → 0.646766 | 8 / 3 |
| [12.50 mil，固定地孔](file:///E:/HomeProject/free-router/runs/phase-20261213/matrix-fixed/report.json) | 1.130048 → 0.866568 | 0.671808 → 0.671808 | 4 / 0 |
| [12.50 mil，地孔联动](file:///E:/HomeProject/free-router/runs/phase-20261213/feedback/report.json) | 1.130048 → 0.866568 | 0.671808 → 0.653279 | 8 / 3 |

四组均通过三种冻结检查、命令行重放和独立路径复算。各组 22 个回流检查点均无距离增长。12.40 mil 组的 SSRX0 经两轮有效调整，先降至 0.653070 mm，再降至 0.646766 mm。只有最后两行使用同一份输入，可以直接对照地孔联动的效果。其余两行的初始走线和附近障碍均有差异。主结果保留 12.50 mil 参考间距，同时整板最差局部累计差最低。

[12.00 mil 复算](file:///E:/HomeProject/free-router/runs/phase-20261213/audit-auto12.json) · [12.40 mil 复算](file:///E:/HomeProject/free-router/runs/phase-20261213/audit-joint12.4.json) · [12.50 mil 固定地孔复算](file:///E:/HomeProject/free-router/runs/phase-20261213/audit-fixed.json)

### 验收结果

- 44 条差分网络端点组合的几何长度最大变化小于 0.000001 mm。五条跨电容的发送链路最大差值为 0.102259 mm，工程上限 0.127 mm。DP20 镜像分支的最大差值为 0.773128 mm，工程上限 1.27 mm。
- 22 个回流检查点均有参考孔，7 个距离缩短、15 个不变。SSRX0 最远为 35.9926 mil，DP12 为 26.0605 mil。差分线到其他非地过孔的八边形间距最小为 12.502 mil，要求 12.50 mil。
- [冻结检查](file:///E:/HomeProject/free-router/runs/phase-20261213/feedback/physical/report.json)的 raw、registered、bodies 三项均为 0 违规、0 未连。U1.77 散热焊盘原有的 9 个地孔保持不变。实际制板仍需确认散热孔工艺，并在编辑器重新铺铜和检查。此次未改写在线工程。
- 这里采用项目的几何长度和间距规则。换层点局部长度差没有套用整条路径的限值。阻抗、传播时延、串扰和眼图仍需依据实际叠层与电气模型验证。

## 哪些位置值得改变走线方式

后续的 [折弯重布](file:///E:/HomeProject/free-router/docs/turn-transfer.md) 已在保持过孔和端到端长度的情况下改变走线方向。DP12 降到 0.738602 mm，DP6 降到 0.479884 mm。下表保留重布前的模型和线段编号，供复核搜索边界。

[explain-transitions](file:///E:/HomeProject/free-router/free_router/transition_limits.py)根据当前最差换层点求一个线性模型的改善上限。用不等式的非负乘子与等式约束重建目标系数，将剩余误差的一范数乘以位移上限加入保守余量。求解预算不足时返回 `indeterminate`。计算固定走线方向、间距分隔面与参考孔归属，未包含所有非线性验收条件。变更拓扑后需要重算。

| 对象 | 当前模型改善上限，mm | 可复查的限制 |
| --- | ---: | --- |
| DP12 | < 0.000001 | 线段 251 已达到长度下限。过孔 8 对线段 279，过孔 9 对线段 255，两处均无剩余量 |
| DP8 | 0.003036 | 地孔 122 对信号孔 13 的间距、信号孔 11 与 13 的间距和回流距离 |
| DP19 | 0.003556 | 信号孔 0 的回流、线段 78 对其他网络的过孔 60、线段 83 的长度 |
| DP17 | 0.006700 | 仍需实际试布与回流检查 |
| DP6 | 0.166428 | 上限包含可尝试联动的地孔。部分候选在参考层覆盖检查中被剔除 |

编号使用本版导出数组的零起始下标。[上限与约束明细](file:///E:/HomeProject/free-router/runs/phase-20261213/refined-limits.json)中前三项均低于 0.005 mm 的收录门槛。DP12 适合重选换层孔两侧的进出线方向，DP19 可将其他网络过孔 60 一并纳入局部拆线重布。这些数字仅适用于当前局部模型。

## 整板复现

从不含走线、弧线和过孔的输入出发，程序先完成布线，再将 CV14 左移 24 mil，联合重布 DP17、DP19 和 DP14。随后执行平行段和换层优化。整个过程无需手动移动器件或指定折点。

[逐阶段比对](file:///E:/HomeProject/free-router/runs/phase-20261213/reproducibility.json) · [流水线选中结果](file:///E:/HomeProject/free-router/runs/phase-20261213/fresh/selection.json) · [流水线最终铜线](file:///E:/HomeProject/free-router/runs/phase-20261213/fresh/balanced/tracks.json) · [比对程序](file:///E:/HomeProject/free-router/bench/verify_transition_pipeline.py)

前四阶段与另一轮空板运行逐文件一致。第五阶段与独立运行的四轮版逐文件一致，搜索记录与复核数值也相同。每阶段核对板数据、布局、设计规则、原理图、DSN 和走线，并重新读取冻结检查。最终 `tracks.json` 的 SHA-256 为 `a4a2a04a53acfd9b84c3749d4e17a22750310b03a3596d13db559b042e19fd6c`。

## 复跑

在工程根目录的 PowerShell 中运行。示例使用本机已有的 Java、路由器与 DSN 转换脚本。每次写入新目录，命令行的 `--verify` 则仅读取指定结果并重新求解比对。可为 `fit-transitions` 增加 `--fixed-ground` 固定地孔，或用 `--lock-net` 保护指定网络。

```powershell
$ErrorActionPreference='Stop'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$job = "runs/transition-$(Get-Date -Format yyyyMMdd-HHmmss)"
$parent = 'runs/parallel-20261213/rebuilt'
$common = @('--layer-z', $z, '--channels', $channels, '--reference-gap', '12.5', '--check-clearance', $jar, $prep)

python -B -m free_router.cli fit-transitions --work $parent @common --passes 4 --out "$job/direct"
python -B -m free_router.cli fit-transitions --work $parent @common --passes 4 --out "$job/direct" --verify
python -B -m free_router.cli explain-transitions --work "$job/direct" --layer-z $z --reference-gap 12.5 --out "$job/limits.json"

python -B -m bench.route_with_returns --work $fixture --source $source @common `
  --supply-array 4 --via-size 18 8 --fit-parallel --fit-passes 4 `
  --fit-transitions --transition-passes 4 --out "$job/cold"

python -B -m bench.verify_transition_pipeline --work $fixture --reference runs/phase-20261213/cold4 `
  --standalone "$job/direct" --cold "$job/cold" --layer-z $z --channels $channels --out "$job/replay.json"

python -B -m bench.transition_view --source "$job/cold/parallel" --dest "$job/cold/balanced" `
  --routed "$job/cold/routed" --layer-z $z --channels $channels --out "$job/review.html"
```

[整板流水线](file:///E:/HomeProject/free-router/bench/route_with_returns.py)只有在上一阶段回流限制全部满足后才执行可选的后处理。无有效收益或验收失败时保留上一个合格版本，具体选中目录见 `selection.json` 的 `selected` 字段。两种优化的默认轮数均为 1，可分别指定 1 至 8 轮。
