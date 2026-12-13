# 差分换层、耦合与回流的联合优化

**建议采用综合版。** 在 55 × 55 mm 六层 VL822 上，从上轮综合版继续执行两轮 `pareto-fit`。104 个网络全部连通，过孔仍为 192 个。5 对有换层的点对点差分线共复测 138 项，49 项改善，89 项持平，0 项退步。最大换层累计差仍在 SSRX0，数值为 0.646131 mm。

[综合版铜线](file:///E:/HomeProject/free-router/runs/pareto-20261214/auto/guard/tracks.json) · [交互图](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP8) · [两轮选择记录](file:///E:/HomeProject/free-router/runs/pareto-20261214/auto/selection.json) · [138 项原始读数](file:///E:/HomeProject/free-router/runs/pareto-20261214/comparison.json) · [最终复核](file:///E:/HomeProject/free-router/runs/pareto-20261214/auto/guard-audit.json)

## 本轮改变了哪些铜线

相对[上轮综合版](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/refitted/tracks.json)，共移动 9 个信号过孔、4 个地孔，并调整相连的线段。板框、布局、层叠、器件与网络连接保持原样。

| 差分对 | 原局部峰值 mm | 新局部峰值 mm | 标称间距平行段增加 mm | 最近地孔距离合计缩短 mil |
|---|---:|---:|---:|---:|
| [DP8](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP8) | 0.414048 | 0.406017 | 0.501198 | 3.784319 |
| [DP6](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP6) | 0.410390 | 0.395092 | 0.038673 | 0.486822 |
| [DP12](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP12) | 0.527321 | 0.527321 | 0.004124 | 3.347709 |
| [DP19](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP19) | 0.544228 | 0.544228 | 0.643234 | 0 |
| [DP17 · SSRX0](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP17) | 0.646131 | 0.646131 | 0 | 0 |

局部峰值取从两端到每个换层点的 P/N 累计长度差绝对值的最大值，包含跨层孔壁。平行段按每对 P、N 增量的较小值计一次，合计增加 **1.187230 mm**。回流距离取各信号孔到最近合格地孔的中心距，合计缩短 **7.618850 mil**。这些量用于比较几何。实际阻抗、回流电感和眼图尚未实测。

## 为什么保留综合版

同一程序也跑了上一轮的低峰值候选，相对该候选自身的起点，67 项改善，71 项持平。两条分支分别回溯到相同的第七阶段导出，核对了六份文件、离线检查、铜线哈希和后续各步父子关系。

在[分支对照图](file:///E:/HomeProject/free-router/runs/pareto-20261214/branches.html#DP17)中，“原方案”为本轮综合版，“新方案”为本轮低峰值版。低峰值版有 12 项改善、108 项持平、18 项退步。SSRX0 峰值低 0.005899 mm，但标称间距平行段短 0.052549 mm，最近地孔距离合计增加 2.232761 mil。DP19 最短线段从 5.470 降到 3.483 mil。因此继续以综合版为默认起点，保留另一个候选用于后续拓扑搜索。

[低峰值铜线](file:///E:/HomeProject/free-router/runs/pareto-20261214/alternate/guard/tracks.json) · [低峰值版相对自身的变化](file:///E:/HomeProject/free-router/runs/pareto-20261214/alternate/selection.json) · [两版直接比较](file:///E:/HomeProject/free-router/runs/pareto-20261214/branches.json)

## SSRX0 的局部限制

[放宽到 24 mil 的约束报告](file:///E:/HomeProject/free-router/runs/pareto-20261214/limits-24.json)与交互图中 5 mil 的结果一致。在固定走线方向、避障边界和回流孔分配的局部线性模型内，DP17 的局部峰值最多还能降低不到 0.000001 mm。约束包括信号孔 183 和 185 的净距、SSRX0− 线段 1261 与 DP19 信号孔 2 的净距，以及地孔 126、128 周围的间距和回流要求。孔号和线段号均取本次导出数组的零基索引。

这项估算适用于现有拓扑。DP12 和 DP6 的模型上限分别为 0.084841 和 0.057229 mm，加入标称平行段、焊盘出线与完整回流约束后，本次搜索未得到进一步改善的合格铜线。

## 通用求解过程

1. 按换层局部峰值从大到小处理符合条件的点对点差分对。一次联动该对的折弯、信号过孔和可移动地孔，共用地孔还要满足其他使用者的回流约束。分支线、锁定网络和原本固定的几何保持不动。
2. 在保持走线方向、每根线端到端长度和层序的条件下，分别限制每处正反向长度差、每根线三种距离下的耦合覆盖、最短线段和焊盘出线。若多段线接触同一焊盘，固定它们的共用顶点，防止中心线长度与实际连通路径的变化不一致。
3. 使用仓库自带的线性求解器，在每轮位移上限内尝试三个目标方向及至多三个半径。候选在实际铜线上复测。覆盖不足时补充约束再求解，地孔失去参考面覆盖时尝试固定该孔。每轮默认最多 60,000 次单纯形换基。
4. 只保留至少一项长度改善达到 0.005 mm 或回流距离合计改善达到 0.05 mil 的候选。剔除被其他候选全面压过的方案，在剩下的方案中依次优先考虑局部峰值、标称平行段、回流距离和近距覆盖。加权目标仅用于生成候选，选板时各指标分别比较。
5. 主轮默认单轴位移上限为 18 mil。第二轮使用 `--plane-aware --reach 5`，将地孔限制在原栅格内，对附近信号孔避空区增加约束，再复核原始铺铜多边形和栅格覆盖。两个分支完成两轮后各追加一次常规搜索，均未找到达到门槛的候选。这个结果只适用于当前局部模型和预算。
6. 自动流程逐轮复核，并将累计结果与初始输入比较。没有收益时沿用父版本，出现复核错误时保留上一份合格铜线并返回失败状态。独立比较器对双向长度、每根线三项覆盖、各端三档首次靠近距离、最近地孔及最短线段逐项比较，变化绝对值不超过各自单位的 0.000001 计为持平。

[求解器](file:///E:/HomeProject/free-router/free_router/pareto_fit.py) · [自动流程](file:///E:/HomeProject/free-router/bench/pareto_pipeline.py) · [独立复核](file:///E:/HomeProject/free-router/bench/audit_transition_balance.py) · [分项比较](file:///E:/HomeProject/free-router/bench/transition_comparison.py) · [回归测试](file:///E:/HomeProject/free-router/tests/test_pareto_fit.py)

## 验收边界

- 三项离线检查 `raw`、`registered`、`bodies` 均为 0 违规、0 未连接。19 对点对点差分换层对称。5 条串接电容的 TX 通道全程最大差为 0.102259 mm，工程限值为 0.127 mm。镜像分支 DP20 单独复核，原值 0.773128 mm 保持不变。
- 22 处回流检查均找到参考地孔。另加的一格余量检查使用 2.5 mil 栅格，地孔 131、132 已通过，仍有地孔 191 的同一处采样点在 Inner1 与 Inner4 落入避空区。该采样格中心为 (716.25, 1591.25) mil，地孔 191 与 SSRX0− 信号孔 186 的中心距为 24.052 mil。点击[地孔 191 所在的 SSRX0](file:///E:/HomeProject/free-router/runs/pareto-20261214/main.html#DP17)再点“孔 191”查看紫框。这个额外余量项独立于离线 DRC。
- U1.77 下原有 9 个散热孔保留，制板前仍需确认孔处理工艺。此处为离线阶段记录。后续已更新立创、重铺铜并进行原生 DRC，实测避空和新版检查结果详见[在线复核记录](file:///E:/HomeProject/free-router/docs/editor-planes.md)。

## 本机复跑

从仓库根目录运行下列 PowerShell。保留两个已复核的上游目录和原有环境，输出到新目录。若只复跑综合版，运行前两条 `pareto_pipeline` 命令和第一条 `transition_view` 即可。每次正常执行会创建新目录，追加 `--verify` 会复算并核对已有导出。

```powershell
$ErrorActionPreference='Stop'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$dst = Join-Path 'runs' ('pareto-replay-' + (Get-Date -Format yyyyMMdd-HHmmss))
$a = 'runs/exchange-20261213/fresh'
$b = 'runs/sweep-20261213/cold'
python -Bu -m bench.pareto_pipeline --selection runs/exchange-20261213/fresh/refitted-selection.json --layer-z $z --channels $channels --check-clearance $jar $prep --out "$dst/auto"
python -Bu -m bench.pareto_pipeline --selection runs/exchange-20261213/fresh/refitted-selection.json --layer-z $z --channels $channels --check-clearance $jar $prep --out "$dst/auto" --verify
python -Bu -m bench.pareto_pipeline --selection runs/sweep-20261213/cold/selection.json --layer-z $z --channels $channels --check-clearance $jar $prep --out "$dst/alternate"
python -Bu -m bench.pareto_pipeline --selection runs/sweep-20261213/cold/selection.json --layer-z $z --channels $channels --check-clearance $jar $prep --out "$dst/alternate" --verify
python -Bu -m bench.transition_view --source $a/refitted `
  --through "$dst/auto/main" `
  --dest "$dst/auto/guard" `
  --routed $a/routed --layer-z $z --channels $channels `
  --out "$dst/main.html" --comparison-out "$dst/comparison.json"
python -B -m free_router.cli explain-transitions --work "$dst/auto/guard" --layer-z $z --reference-gap 12.5 --reach 24 --out "$dst/limits-24.json"

python -Bu -m bench.transition_view --source $b/reconstructed `
  --alternate-source $a/reconstructed `
  --alternate-through $a/guarded `
  --alternate-through $a/guarded-2 `
  --alternate-through $a/guarded-3 `
  --alternate-through $a/coupled `
  --alternate-through $a/coupled-2 `
  --alternate-through $a/coupled-3 `
  --alternate-through $a/coupled-4 `
  --alternate-through $a/refitted `
  --alternate-through "$dst/auto/main" `
  --alternate "$dst/auto/guard" `
  --through $b/guarded `
  --through $b/guarded-2 `
  --through $b/coupled `
  --through $b/refitted `
  --through "$dst/alternate/main" `
  --dest "$dst/alternate/guard" `
  --routed $a/routed --layer-z $z --channels $channels `
  --out "$dst/branches.html" --comparison-out "$dst/branches.json"
```

本次分步运行和自动流程输出的综合版铜线 SHA-256 同为 `827e33e9f5fec3dc5febcc7b8fb89fa3e7c72806f852792ba2b8c469a44d3527`。两条分支都可使用 `--verify` 复算。上述复跑以已通过验证的上游板为输入。

其他项目可用 `python -m free_router.cli pareto-fit --help` 查看独立入口。输入应为已连通、换层对称、带差分声明与间距矩阵的工作目录。按项目指定层高、参考净距、检查程序和串联通道，必要时使用 `--lock-net`。优化器沿用现有拓扑，适合完成布通后的精修。要继续压低本例的 SSRX0 局部峰值，下一步可改变过孔两侧的折弯拓扑，并把相邻网络作为可联动对象，继续用同一套比较器验收。
