# 自动恢复差分回流与旁路电容协同重布

55 × 55 mm 六层 VL822 从空板重跑三档，104 网全部接通。工具在固定布局上先移动差分过孔、拐点和回流孔，再从受阻区域找出 CV14。允许调整一颗电容后，DP12 两个换层点到最近地孔的距离均为 **26.0605 mil**，优于严格重布的最远值 26.7553 mil。此时 SSRX0 的最远回流仍高于严格重布。后续[三对联合重布](file:///E:/HomeProject/free-router/docs/joint-return.md)已将三档 SSRX0 最远回流分别缩短至各自严格版以下。

[切换 CV14 移动前后](file:///E:/HomeProject/free-router/runs/guard-20261213/bypass-12.5.html#DP12) · [查看 SSRX0 第二处换层](file:///E:/HomeProject/free-router/runs/guard-20261213/returns-12.5.html#via-DP17-2) · [查看严格重布和固定布局](file:///E:/HomeProject/free-router/runs/guard-20261213/choice-12.5.html#DP17) · [最终 PCB 快照和复核数据](file:///E:/HomeProject/free-router/runs/guard-20261213/refined12.5/)

## 三档结果

目标为差分走线到异网非地过孔的八边形铜边间距，排除同对内部。回流距离按换层点到最近相应参考地孔或通孔焊盘的中心距离计算。严格重布和自动择优均从同一器件位置开始。表中 SSRX0 的前值为上次全板自动择优的结果，后值为本轮结果。微调 CV14 只改变 DP12 的两处回流。

| 目标 / 实测最小间距 mil | SSRX0 本轮前后 mil | SSRX0 严格版 mil | 全板最远回流 mil | 比严格版少的整板线长 mm | 最终结果 |
| --- | --- | ---: | ---: | ---: | --- |
| 12.25 / 12.250 | [59.875 → 50.409](file:///E:/HomeProject/free-router/runs/guard-20261213/returns-12.25.html#via-DP17-2) | 36.243 | 63.936 | 5.531 | [布局对照](file:///E:/HomeProject/free-router/runs/guard-20261213/bypass-12.25.html#DP12) · [复核](file:///E:/HomeProject/free-router/runs/guard-20261213/refined12.25/report.json) |
| 12.40 / 12.402 | [59.605 → 53.172](file:///E:/HomeProject/free-router/runs/guard-20261213/returns-12.4.html#via-DP17-2) | 36.654 | 63.780 | 5.703 | [布局对照](file:///E:/HomeProject/free-router/runs/guard-20261213/bypass-12.4.html#DP12) · [复核](file:///E:/HomeProject/free-router/runs/guard-20261213/refined12.4/report.json) |
| 12.50 / 12.502 | [59.512 → 53.179](file:///E:/HomeProject/free-router/runs/guard-20261213/returns-12.5.html#via-DP17-2) | 36.659 | 63.780 | 0.361 | [布局对照](file:///E:/HomeProject/free-router/runs/guard-20261213/bypass-12.5.html#DP12) · [复核](file:///E:/HomeProject/free-router/runs/guard-20261213/refined12.5/report.json) |

- 三档均有 191 个过孔，比严格重布少 5 个。19 对点对点差分换层对称，含孔壁的端到端最大差为 0.102259 mm，20 次单线换层。另有 DP20 镜像分支，最坏路径差 0.773128 mm，单列统计。
- 12.50 mil 档固定布局移动 6 个信号孔、3 个地孔并修改 58 段线。22 处回流中 6 处缩短，其余保持。12.25 mil 档拒绝了一个参考面覆盖不足的 SSRX0 候选，改用固定地孔，4 处缩短。
- DP12 三档均为 54.1165 → 46.4145 → 26.0605 mil。布局优化阶段只改动 CV14、两条供电支路、一条地线和两个地孔。CV14 在底层沿 X 轴平移 −24 mil，即 −0.6096 mm，角度保持 225°。两条供电支路各缩短 0.2522 mm。U1.24 到 CV14.2 的含孔壁路径从 5.5063 缩至 5.2541 mm，接地线从 0.7184 增至 0.9398 mm，两段合计缩短 0.0308 mm。整板平面线长减少 0.2836 mm。原有地孔直径和钻径保持 18 / 8 mil。
- 相对严格版，12.50 mil 下 DP19 分层差从 0.62036 增到 0.65321 mm，最大换层点累计差从 0.64874 增到 0.65312 mm。DP8 较长一线增加约 0.043 mm。SSRX0 的差距为 16.520 mil。参见[严格版对照](file:///E:/HomeProject/free-router/runs/guard-20261213/metrics-12.5.json)，该文件比较严格版与移件前的候选。
- 三档的原始导入、端点配准和铜体接触检查均为零违规、零未连。复核包括 1 mil 与 2 mil 网格的地平面连通、U1.77 原有 9 个散热孔和所有参考换层点。最小间距余量仅 0 至 0.002 mil。以上为离线几何与连通检查，仍需编辑器原生覆铜、DRC、阻抗与实测时延验证。线上工程未修改。

## 求解器和适用范围

1. [逐对回流优化](file:///E:/HomeProject/free-router/free_router/return_guard.py)在自适应布线确认有更好的同布局整板候选后自动运行。优先处理最远回流增加至少 0.25 mil 的差分对。用 32 边内接多边形同步收紧一对的最坏回流半径，每个点保留自己的旧距离上界。保留线段方向、分层有符号长度差、双端累计差、耦合覆盖和孔径。末端通孔焊盘可匹配 0.08 mil 内的固定引线端。最多处理 6 对、4096 个迭代预算单位，每轴最多移动 24 mil。至少改善 0.25 mil 才接受。工具保留严格版用于失败回退。[独立复核](file:///E:/HomeProject/free-router/bench/audit_return_guard.py)恢复改动前的原始铜线，并重新测量每一处回流和差分路径。
2. [地孔可用区域分析](file:///E:/HomeProject/free-router/free_router/return_window.py)把目标圆的外接正方形递归四分。区域中心半径等于孔环外半径减去正方形半对角线的圆，包含在该区域任意位置的完整孔环外圆中。若这个内圆已与禁布区域冲突，整格均可排除。只有全部格子排除才报告 excluded，超预算报告 unknown。candidate 只通过本步的铜间距与原始参考面多边形筛查。每个目标最多独立检查 12 个周边对象。
3. [12.50 mil 的阻挡记录](file:///E:/HomeProject/free-router/runs/guard-20261213/owners-12.5.json)显示，固定 SSRX0、原始平面和独立地孔要求时，保留 DP14 或 DP19 中任一对就足以封住第二处负端换层的目标圆。两对是下一轮联合重布的必要参与者。[后续复核](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.5/report.json)确认三对同时重布可以恢复目标。若允许改变 SSRX0 自身走向或参考面，需重新分析。[12.25 mil](file:///E:/HomeProject/free-router/runs/guard-20261213/owners-12.25.json)的必要对象不同。
4. [布局协同求解](file:///E:/HomeProject/free-router/free_router/return_bypass.py)以独立复核通过的完整布线为输入，自动选择两个换层点共同受阻的、有明确供电归属的可移动旁路电容。现支持两条供电支路、单条地线和专用地孔的拓扑。先在两个换层点的垂直平分线上寻找共享地孔，再按 4 mil 网格试移器件，重接两条供电支路和接地线。单次最多调整一颗器件。每条供电支路保持原线宽且不得增长，每条支路与接地线合计长度也不得增加。保留原候选并向新目录输出结果。
5. [布局复核与导出](file:///E:/HomeProject/free-router/bench/refine_return_windows.py)重读导出的元件、DSN 与铜线，检查焊盘、供电端点、机械包络、地孔、钻孔、差分路径以及原有焊盘接触。只有三种冻结检查和复核全部通过才发布。[对照页生成器](file:///E:/HomeProject/free-router/bench/bypass_view.py)再次匹配输入输出摘要、物理报告和导出坐标。

## 复跑

以下 PowerShell 命令在仓库根目录执行。示例采用归档的空板、层叠和独立验收输入。请给新运行使用空闲路径。布局优化是单独的离线步骤，允许平移一个未锁定的旁路电容，固定布局结果保持不变。

```powershell
$ErrorActionPreference='Stop'
$root = "runs/replay-guard-12p5"
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$name = 'fixed12.5'
$out = "$root/$name"
$review = "$root/checked-$name.json"
if(Test-Path -LiteralPath $out) {throw "existing output"}
python -Bu -m free_router route-pairs --work $fixture --reference-gap 12.5 --adaptive-reference --budget 120000 --placement-limit 0 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.return_windows --routed $out --review $review --out "$root/owners.json"
if ($LASTEXITCODE) { throw 'Analysis failed' }
python -B -m bench.refine_return_windows --routed $out --review $review --layer-z $z --router $jar --prep $prep --out "$root/refined"
if ($LASTEXITCODE) { throw 'Layout refinement failed' }
python -B -m bench.bypass_view --routed $out --review $review --layer-z $z --refined "$root/refined" --out "$root/bypass.html"
```
