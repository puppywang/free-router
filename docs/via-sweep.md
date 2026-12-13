# 紧邻过孔的换层搜索与两条布线路径的复核

55 × 55 mm 六层 VL822 有两个通过离线检查的候选。**保留原方案作为综合基线**。新方案的 SSRX0 与 DP19 峰值更低，原方案的标称间距平行段较长，部分位置的地孔更近，DP19 最短线段也较长。这里的局部峰值是从两端沿铜线分别算到每对换层点的 P/N 累计长度差最大值，包含孔壁。端到端差单独验收。

[SSRX0 交互对照](file:///E:/HomeProject/free-router/runs/sweep-20261213/main.html#DP17) · [DP19 交互对照](file:///E:/HomeProject/free-router/runs/sweep-20261213/main.html#DP19) · [分项数据](file:///E:/HomeProject/free-router/runs/sweep-20261213/comparison.json) · [原方案](file:///E:/HomeProject/free-router/runs/exchange-20261213/fresh/refitted/tracks.json) · [新候选](file:///E:/HomeProject/free-router/runs/sweep-20261213/refitted/tracks.json)

| 导出铜线复测 | 原方案 | 新候选 |
|---|---:|---:|
| SSRX0 最大局部差，mm | 0.646131 | 0.640232 |
| DP19 最大局部差，mm | 0.544228 | 0.542141 |
| SSRX0 标称间距平行段，mm | 22.743200 | 22.666458 |
| DP19 标称间距平行段，mm | 11.588913 | 11.432607 |
| SSRX0 正线首孔到最近地孔，mil | 26.637 | 28.214 |
| SSRX0 最远回流孔距，mil | 35.993 | 35.993 |
| DP19 最远回流孔距，mil | 61.331 | 61.999 |
| DP19 最短线段，mil | 5.470 | 3.483 |

两版分别从相同的第七阶段继续优化。新分支每一步都要求相对父版本保持覆盖长度、回流约束和首次靠近位置。两条分支最后的铜线仍有取舍。与原方案相比，新候选的平行段合计减少 0.233047 mm，每对按 P 和 N 中较小的增量计一次。按标称中心距加 0.5 mil 复算，SSRX0 与 DP19 在主控端首次靠近另一根线的位置分别推迟约 1.106 和 1.247 mil。交互图中橙色标记这些变化。

## 工具怎样找到新路径

1. [过孔搜索](file:///E:/HomeProject/free-router/free_router/via_sweep.py) 只对距最小中心距不超过 0.5 mil 的紧邻差分过孔尝试替代方向。在原有两孔净距圆上，依次尝试相对初始法线的 −6°、+6°、−12°、+12°。每个候选都要求沿该方向的投影足以容纳两孔半径、规则净距和 0.002 mil 余量。转动的是约束方向，实际走线保持原方向。每对最多使用剩余总预算中的 4800 步。
2. [约束恢复](file:///E:/HomeProject/free-router/free_router/linear_move.py) 允许搜索从新半平面之外开始。以进度变量同步恢复线长和几何约束，只有进度到达 1 且原始约束逐一通过才重建铜线。对平行段投影及两侧近邻覆盖重新测量并添加约束。当地孔不再被地平面覆盖时，固定有问题的孔再求解。没有更好的合格结果就保留普通搜索的候选。
3. [折弯重建](file:///E:/HomeProject/free-router/free_router/bend_refit.py) 先尝试将长度小于线宽的短段伸长。首次恢复失败且原板存在完全相同的短段时，可固定其两个端点再试一次。新建和移动过的线段继续受最短长度约束。[复核器](file:///E:/HomeProject/free-router/free_router/turn_check.py) 按网络、层、端点、线宽及圆弧信息核验被固定的线段。旧报告可按原算法回放。
4. [分支对比](file:///E:/HomeProject/free-router/bench/transition_comparison.py) 先检查相同的端到端长度及层顺序，再为有换层的各对分别记录双向累计差、每根线的三种覆盖长度、三档首次靠近位置、回流孔距和最短段。每个值按本单位的 0.000001 容差分类。同时有改善和退步就记为 `tradeoff`，保留两份结果。交互图的改善上限仅适用于图中给定的方向、边界和回流孔分配。

## 实际选择过程

| 已通过的阶段 | SSRX0 峰值，mm | DP19 峰值，mm | 变化 |
|---|---:|---:|---|
| 共同起点 | 0.653279 | 0.641964 | 已完成七阶段自动布线 |
| 第一次保护出线 | 0.640232 | 0.641964 | 首对过孔采用 +6° 约束，固定地孔 191 后重算 |
| 第二次保护出线 | 0.640232 | 0.627020 | DP19 进一步降低换层差 |
| 联合调整 | 0.640232 | 0.627020 | 标称间距平行段增加 0.043720 mm |
| 折弯重建 | 0.640232 | 0.542141 | 固定原有短斜线后，平行段再增加 0.105866 mm |

第三次保护出线和第二次联合调整都返回无增益。重建阶段检查 96 个候选，60 次尝试固定已有短段，最终有 2 个候选进入铜线检查。DP6、DP8、DP12 与原方案的局部峰值一致。参考间距目标 12.5 mil，实测最小 12.502 mil。

[独立测量](file:///E:/HomeProject/free-router/runs/sweep-20261213/refitted-audit.json) · [折弯重建报告](file:///E:/HomeProject/free-router/runs/sweep-20261213/refitted/report.json)

整板共 104 网、192 孔。raw、registered、bodies 三种离线冻结检查均为零未连、零违规。19 对点对点差分的换层顺序对称，22 个回流测点无缺失。5 条串联通道最大端到端差为 0.102259 mm。镜像分支 DP20 单列，最大 0.773128 mm。板上 U1.77 散热焊盘原有的 9 个地孔仍需板厂工艺确认。在线 LCEDA 铺铜和编辑器 DRC、阻抗、时延及眼图尚未验证。

[四层与六层测试](file:///E:/HomeProject/free-router/tests/test_via_sweep.py) 中，四层合成通道首对孔的净距余量为 0.02 mil，普通算法保持原状，角度搜索将峰值从 0.279400 降到 0.233317 mm。镜像后方向由 +6° 变为 −6°，改善量一致。同板另外两份 12.0 和 12.4 mil 快照的内存试算都没有选用过孔角度方案。两份快照各试了 96 个折弯重建候选，均没有额外收益。跨项目成功率尚未查明。

## 检查点和复跑

本次从空白铜层开始，在完成前七阶段后因运行中的 Python 进程已加载旧模块而中断。用独立测量还原[第七阶段选择记录](file:///E:/HomeProject/free-router/runs/sweep-20261213/cold/prefix-selection.json)，核对每个导出的原始文件、冻结报告、父版本哈希和严格回流限制，确认与历史检查点一致后，用新进程接续。从空白铜层开始的 [11 阶段独立复核](file:///E:/HomeProject/free-router/runs/sweep-20261213/full.json) 已通过。最终 [自动选择记录](file:///E:/HomeProject/free-router/runs/sweep-20261213/cold/selection.json) 与独立分步运行指向相同的铜线。后四阶段的求解计划、输出清单和审计结果逐项相同。最终铜线 SHA-256 为 `b4393b499ac539cac4db685db9c4623403f164619cba643a7af2b6053ffe375d`。

[流水线](file:///E:/HomeProject/free-router/bench/route_with_returns.py) 现在会在进入首轮保护出线前，将已选定的换层结果保存为 `prefix-selection.json`。若此处中断，且尚无 `selection.json` 和首轮导出目录，可用 [finish_shared](file:///E:/HomeProject/free-router/bench/finish_shared.py) 加 `--from-prefix --guard-cycles 4 --sweep-vias` 恢复这一轮。它会验证输入清单、层叠、通道、DRC 引擎、既有审计和回流限制，已有结果目录不会被覆盖。后续联合优化与重建按[原续跑方法](file:///E:/HomeProject/free-router/docs/bend-refit.md)执行。


在本机工程根目录的 PowerShell 中执行。复用已有输入、参考结果和 DRC 工具，写入全新目录。每次导出都检查输入及铜线哈希。单独运行 `fit-transitions --sweep-vias` 会启用出线保护，`--shared-returns` 另行控制共用回流孔。流水线在第一次保护出线时启用角度搜索。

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
$dst = Join-Path 'runs' ('sweep-replay-' + (Get-Date -Format yyyyMMdd-HHmmss))
$old = 'runs/exchange-20261213/fresh'
$ref = 'runs/sweep-20261213'
python -Bu -m bench.route_with_returns --guard-cycles 4 --joint-cycles 4 --refit-transitions --sweep-vias --exchange-transitions `
  --fit-parallel --fit-passes 4 --rebuild-transitions --fit-transitions --transition-passes 4 `
  --work $fixture --source $source --layer-z $z --channels $channels --reference-gap 12.5 `
  --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out "$dst/cold"
if ($LASTEXITCODE -ne 0) {throw 'Cold route failed'}
python -Bu -m bench.verify_transition_pipeline --work $fixture --reference runs/turn-20261213/fresh `
  --exchange runs/exchange-20261213/first --reconstructed runs/exchange-20261213/second `
  --guard-reference $ref --joint-reference runs/sweep-20261213/coupled `
  --standalone runs/sweep-20261213/refitted --cold "$dst/cold" --layer-z $z --channels $channels --out "$dst/full.json"
if ($LASTEXITCODE -ne 0) {throw 'Replay failed'}
python -Bu -m bench.transition_view --source $old/reconstructed `
  --alternate-through $old/guarded --alternate-through $old/guarded-2 --alternate-through $old/guarded-3 `
  --alternate-through $old/coupled --alternate-through $old/coupled-2 --alternate-through $old/coupled-3 `
  --alternate-through $old/coupled-4 --alternate $old/refitted `
  --through $ref/guarded --through $ref/guarded-2 --through $ref/coupled `
  --dest $ref/refitted --routed $old/routed --layer-z $z --channels $channels `
  --out $dst/main.html --comparison-out $dst/comparison.json
if ($LASTEXITCODE -ne 0) {throw 'Comparison failed'}
```
