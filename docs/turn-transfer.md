# 跨换层点调长和差分折弯重布

55 × 55 mm 六层 VL822 从空板自动跑完六个阶段。全板点对点差分线的最大换层点累计长度差从 **1.130048** 经 **0.866568** 降至 **0.738602 mm**。末轮保留布局、全部过孔和每根线的有效端到端长度，直线段由 1315 减至 1289，标称间距平行段合计增加 **2.934953 mm**。

[DP6 两处调长对照](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP6) · [DP12 换层孔两侧](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP12) · [SSRX0](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP17) · [整板铜线](file:///E:/HomeProject/free-router/runs/turn-20261213/fresh/reconstructed/tracks.json) · [六阶段核对](file:///E:/HomeProject/free-router/runs/turn-20261213/replay.json)

## 结果怎么读

在各对的同序号换层点，分别计算从两个端点走到该点的 P、N 累计路径差，计入实际经过的孔壁。表中取所有换层点和两个方向中的最大值。端到端长度按焊盘铜面接触和孔壁计算，原始线段长度之和可能因焊盘内的重叠变化而改变。平行段须同层且中心距在标称值 ±0.5 mil 内，按 P、N 两侧增量的较小值计入，避免重复计算。

| 差分对 | 上一步，mm | 本轮，mm | 平行段增量，mm | 整对线段数 |
| --- | ---: | ---: | ---: | ---: |
| DP6，U1 到 CTX1、CTX2 | 0.866568 | 0.479884 | 2.770627 | 62 → 46 |
| DP12，HSD3 | 0.768055 | 0.738602 | 0.164326 | 38 → 28 |
| DP17，SSRX0 | 0.653279 | 0.653279 | 0 | 保持 |
| DP19 | 0.641964 | 0.641964 | 0 | 保持 |
| DP8 | 0.414048 | 0.414048 | 0 | 保持 |

DP6 降低 44.6%，全板最差位置转到 DP12。本轮峰值降低 14.8%。此前局部模型对 DP12 给出的改善上限小于 0.000001 mm，前提是维持原有走线方向和避障关系。允许合并折弯和重选进出线后，实际降低了 0.029453 mm。

[单独重布 DP12 的对照](file:///E:/HomeProject/free-router/runs/turn-20261213/audit.json)中，整板峰值仍为 0.866568 mm。联动调长分配后，限制整板峰值的两处间距变为底层线段 255 与过孔 8、顶层线段 237 与过孔 9。编号对应本轮导出数组，从 0 开始。在 [DP12 复核图](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html#DP12)下方选择相应按钮可放大。固定当前走线方向与间距分隔面时，该对进一步改善的上限低于 0.000001 mm。

**DP12 的取舍。** 标称中心距 11.5 mil。沿 U1 焊盘出线到首次进入 12 mil 范围的距离，P 从 12.863 增至 15.151 mil，N 从 12.863 增至 19.606 mil。以 23 和 27 mil 为界，两根线从 U1 端起就处在范围内，USB 座端均缩短。全路径近距覆盖和标称平行段均增加。交互图中白色虚线叠加另一版，点击图下方的局部放大按钮可检查每个改动区域，出线表用橙色标出变长项。

## 新增搜索能力

1. [重分配调长量](file:///E:/HomeProject/free-router/free_router/tuning_transfer.py)沿焊盘和过孔之间的连续走线查找首尾共线的 45° 调长段。拉直一端后，按释放的长度反求另一端折弯深度。DP6 的 N 线从两处共释放 15.223780 mil，在另一端提前 16.675 mil 进入斜线。该变换移动折点，不移动过孔。
2. 若第一组候选均被拒收，搜索器保留焊盘出线，在后面的斜线上重新分配调长量。每个等腰梯形相对原斜线增加的长度为正交投影乘以 2 − √2。用原来的横向范围、可用直线长度和最短线段约束折弯数量，尝试不同起始位置。在 12.00 mil 样本上，前 18 个候选均会拉长出线。第二轮找到两个幅度较小的折弯，三个距离判据下的出线长度都保持原值。
3. [成对重建折弯](file:///E:/HomeProject/free-router/free_router/turn_transfer.py)以过孔的进出方向为局部坐标系。合并一侧的短折弯，同时调整另一侧，简化过孔另一面的调长段，按两条有效路径分别补足长度。再在间距下限和原有平行段的间距带内调整折点。搜索不依赖板名、位号、网络名或绝对坐标。
4. [导出检查](file:///E:/HomeProject/free-router/free_router/turn_check.py)双向检查新旧中心线的距离，覆盖线段内部。按最终数组重新索引两版线段，核对锁定铜线、孔位、走线连续性、线宽、端点、每个换层点和参考孔。两侧的平行段、近距覆盖、两倍中心距内的覆盖均须保持或增加。两倍中心距及其再放宽 4 mil 的出线长度均不得增加。最小峰值改善量为 0.005 mm。
5. [整板流水线](file:///E:/HomeProject/free-router/bench/route_with_returns.py)先检查回流和间距，再串联可选的精修阶段。无有效改善或验收失败时保留上一个通过的版本。[选择记录](file:///E:/HomeProject/free-router/runs/turn-20261213/fresh/selection.json)给出每阶段父版本及最终目录。当前以规则识别有限的直线和 45° 结构，默认最多验算 96 份候选，适用于已连通、换层对称的点对点链路。未匹配的结构保留原走线。

## 四份已有布线上的结果

各行从相应的四轮换层优化结果继续。样本均来自同一 VL822 设计。12.50 mil 的两行区分上一步是否允许移动地孔，本轮所有输入均固定全部过孔。

| 参考间距 | 全板峰值，mm | 平行段增量，mm | 实际候选数 | 复核 |
| --- | ---: | ---: | ---: | --- |
| 12.00 mil | 1.115809 → 0.855572 | 0.139700 | 42 | [图](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect-12.html#DP6) · [数据](file:///E:/HomeProject/free-router/runs/turn-20261213/audit-matrix-auto12.json) |
| 12.40 mil | 1.115809 → 0.874539 | 0.139700 | 42 | [图](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect-12.4.html#DP6) · [数据](file:///E:/HomeProject/free-router/runs/turn-20261213/audit-matrix-joint12.4.json) |
| 12.50 mil，前一步固定地孔 | 0.866568 → 0.738602 | 2.934953 | 96 | [数据](file:///E:/HomeProject/free-router/runs/turn-20261213/audit-matrix-fixed.json) |
| 12.50 mil，主方案 | 0.866568 → 0.738602 | 2.934953 | 96 | [图](file:///E:/HomeProject/free-router/runs/turn-20261213/inspect.html) · [数据](file:///E:/HomeProject/free-router/runs/turn-20261213/fresh/reconstructed-audit.json) |

## 主方案验收

- 104 网全通，192 孔。19 对点对点差分线换层对称。44 组差分网络端点的有效长度最大变化小于 0.000001 mm。五条串联电容发送通道最大差值为 0.102259 mm，工程限值为 0.127 mm。DP20 分支单独复核，最差 0.773128 mm，限值 1.27 mm。
- 22 个回流检查点最近距离全部保持不变。SSRX0 最远 35.9926 mil，DP12 最远 26.0605 mil。差分线至其他非地过孔的最小八边形间距为 12.502 mil。
- [冻结检查](file:///E:/HomeProject/free-router/runs/turn-20261213/fresh/reconstructed/physical/report.json)的 raw、registered、bodies 三项均为零违规、零未连。[独立路径复算](file:///E:/HomeProject/free-router/bench/audit_transition_balance.py)沿显式线段按序累计，并核对程序的路径结果。间距、回流和冻结报告验证复用工程模块。
- [整板复现](file:///E:/HomeProject/free-router/bench/verify_transition_pipeline.py)从空白铜线检查到最终选择。前五阶段与上一轮逐文件一致。第六阶段与单独运行的六个导出文件、搜索记录和复核数据一致。最终铜线 SHA-256 为 `b7fa025e7ed1a37392b53dfa566ace64facc0b0c82ae9f7d5fc5c64600445c1e`。
- 本次仅改本地离线候选。换层点累计差用于几何优化，端到端限值按对应网络单独验收。原有 U1.77 散热焊盘内的 9 个地孔保留，仍需确认制板工艺。在线重新铺铜、编辑器 DRC、实际阻抗、时延与眼图尚未验证。

## 本机复跑

在工程根目录的 PowerShell 执行。新建时间戳目录，使用已有的路由器和 DSN 转换脚本。若只复跑末轮，可运行到 `--verify` 为止。`--lock-net` 可重复指定锁定网络。其余命令从空白铜线生成候选，核对整条链路并生成交互图。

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
$job = "runs/rebuild-$(Get-Date -Format yyyyMMdd-HHmmss)"
$reference = 'runs/phase-20261213/fresh'
$common = @('--layer-z', $z, '--channels', $channels, '--reference-gap', '12.5', '--check-clearance', $jar, $prep)

python -B -m free_router.cli rebuild-transitions --work "$reference/balanced" @common --out "$job/direct"
python -B -m free_router.cli rebuild-transitions --work "$reference/balanced" @common --out "$job/direct" --verify

python -B -m bench.route_with_returns --work $fixture --source $source @common `
  --supply-array 4 --via-size 18 8 --fit-parallel --fit-passes 4 `
  --fit-transitions --transition-passes 4 --rebuild-transitions --out "$job/cold"

python -B -m bench.verify_transition_pipeline --work $fixture --reference $reference `
  --standalone "$job/direct" --cold "$job/cold" --layer-z $z --channels $channels --out "$job/replay.json"

python -B -m bench.transition_view --source "$job/cold/balanced" --dest "$job/cold/reconstructed" `
  --routed "$job/cold/routed" --layer-z $z --channels $channels --out "$job/inspect.html"
```

[回归测试](file:///E:/HomeProject/free-router/tests/test_turn_transfer.py)覆盖旋转、镜像、极性互换、反向存储、线段重编号、局部范围、拆分调长、锁定、预算耗尽、导出篡改和实板复跑。
