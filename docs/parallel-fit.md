# 固定电气接点的差分对平行段优化

55 × 55 mm 六层 VL822 的 9 对差分线，按标称中心距统计的同层平行段合计从 **185.852 增至 190.644 mm**。所有器件、焊盘、过孔、分叉点和非目标网络保持原位。四层 H723 和 RC4 AIO 的 USB 接口也有改善。

[三板交互对照](file:///E:/HomeProject/free-router/runs/parallel-20261213/verified.html)可拖动、缩放，按空格切换改动前后。青色为正端，橙色为负端，绿色为平行段的中线，白色虚线为另一版的走线。默认打开增量最大的 DP6。图中叠画各信号层，省略铺铜。

| 案例 | 网络 / 过孔 | 同层平行段前 → 后，mm | 增量，mm | 核对的固定接点间路径 | 改动线段 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [VL822](file:///E:/HomeProject/free-router/runs/parallel-20261213/vl4/report.json) | 104 / 192 | 185.852 → 190.644 | 4.792 | 86 | 175 |
| [RC4 AIO](file:///E:/HomeProject/free-router/runs/parallel-20261213/rc/report.json) | 59 / 219 | 11.192 → 12.285 | 1.094 | 13 | 22 |
| [H723](file:///E:/HomeProject/free-router/runs/parallel-20261213/h/report.json) | 58 / 198 | 13.253 → 14.008 | 0.755 | 13 | 30 |

表格只累计有改动的差分对。每对分别求两根线上投影区间的并集，取较短一侧，避免 P、N 重复计数。增量由未舍入的数值计算。三板的 112 段固定接点间路径最大长度变化小于 0.000001 mm。这是导出坐标模型的数值误差，实际制造精度、阻抗和时延需单独验证。

单轮提升 4.3034 mm。第二轮 DP6、DP19 和 DP20 继续增长，第三轮只剩 DP6 有收益，第四轮没有找到更多合格改进。若把每轮输出直接当成下一轮的新起点，DP19 相对原板会偏移 24.0969 mil。现在每轮都保留相对第一版的 24 mil 位移边界，并重新核对最初的所有接点和长度。四轮共消耗 9024 个迭代预算单位，达到单对上限或无解时按该次预算上限扣减。

## 空板复现

从没有走线和过孔的输入独立重跑。初始布线、移动 CV14、联合重布和单轮收尾均逐文件复现。再将新生成的联合重布快照交给四轮求解器，输出与单独复核的四轮版一致。各阶段分别核对板数据、铜线、布局、设计规则、DSN 和原理图文件，并重读三份冻结检查。[逐阶段文件比对](file:///E:/HomeProject/free-router/runs/parallel-20261213/reproducibility.json) · [本轮重建的四轮版](file:///E:/HomeProject/free-router/runs/parallel-20261213/rebuilt/report.json) · [最终铜线](file:///E:/HomeProject/free-router/runs/parallel-20261213/rebuilt/tracks.json)

自动布局把 CV14 左移 24 mil。联合重布 SSRX0、DP14、DP19 后，SSRX0 最远回流距离由 53.1788 降至 35.9926 mil，要求不超过 36.6592 mil。DP12 为 26.0605 mil，要求不超过 26.7553 mil。最后的平行段优化保留了两项结果。

## VL822 逐对结果

| 差分对 | 调整前，mm | 调整后，mm | 增量，mm |
| --- | ---: | ---: | ---: |
| DP6 | 9.5831 | 11.1685 | 1.5854 |
| DP5 | 16.6621 | 17.3961 | 0.7340 |
| DP19 | 10.6987 | 11.3083 | 0.6096 |
| DP12 | 17.3951 | 17.8997 | 0.5046 |
| DP4 | 23.2071 | 23.6215 | 0.4144 |
| DP9 | 15.4047 | 15.7629 | 0.3582 |
| DP16 | 36.8096 | 37.1124 | 0.3028 |
| DP20 | 28.3830 | 28.6217 | 0.2387 |
| DP8 | 27.7082 | 27.7525 | 0.0443 |

- [独立检查](file:///E:/HomeProject/free-router/bench/audit_parallel.py)按焊盘、过孔和分支重建路径。19 对点对点换层顺序对称，计入孔壁后最大端到端长度差 0.102259 mm。五条串联 TX 通道的最大差为 0.102259 mm，项目上限 0.127 mm。镜像分支 DP20 保持 0.773128 mm，单独上限 1.27 mm。20 对中段失耦均为 0。
- SSRX0 的两处负端回流距离保持 35.9926 和 24.6853 mil。这一步没有改变 SSRX0。它的最坏换层点累计差仍为 0.671808 mm，端到端差值与换层处的局部差值分开统计。差分线至其他组非地孔的八边形最小净距为 12.502 mil。
- 原始导入、端点配准和铜体接触三次冻结检查均为 0 违规、0 未连。原有 9 个接地钻孔均位于 U1.77 焊盘，编号为 98 至 106（从 0 开始）。投产前需确认对应焊盘的制板工艺，并在编辑器重新铺铜、运行 DRC。此次未写入在线工程。
- 两块四层板均只改动 USB 接口侧的一对差分线。验证了两种插入方向的端到端路径。原尺寸冻结检查 0 违规、0 未连。机械孔放大后分别保留 4 项与原来相同的引脚间距报告。USB 接口侧中段失耦仍有 H723 1.004661 mm、RC4 AIO 0.914066 mm，集中在交错触点和保护器件附近。

## 剩余的局部长度差

[路径复验报告](file:///E:/HomeProject/free-router/runs/parallel-20261213/bounded/report.json)中的 `audit.pairs` 列出端到端差值和每处换层的双向累计差峰值。计入孔壁，以下五对的端到端差值都小于 0.000001 mm。平行段优化保留全部接点之间的长度，累计差也保持不变。

| 对象 | 换层处最大累计差，mm |
| --- | ---: |
| DP6 | 1.130048 |
| DP12 | 0.768055 |
| DP17 / SSRX0 | 0.671808 |
| DP19 | 0.653123 |
| DP8 | 0.414048 |

后续的[换层点联合优化](file:///E:/HomeProject/free-router/docs/transition-balance.md)已实现不同区段之间的等长重新分配，并联动移动成对的信号孔和回流孔。DP6 的局部累计差降至 0.866568 mm。现有端到端约束只适用于整条路径，局部累计差仍需按实际叠层与时序预算评估。

## 算法和适用条件

1. [优化器](file:///E:/HomeProject/free-router/free_router/parallel_fit.py)沿每根线找到焊盘、过孔、分支、终端。两根线的折点同时进入一个线性规划。每段保留原方向，固定接点间每段路径单独约束总长。预布线和显式锁网会冻结整对。
2. 同层、平行、中心距在设计线宽加间隙的 ±0.5 mil 范围内才记分。求解器用四组端点投影限制重叠长度，保留已有匹配段的法向间距。普通短线不允许继续缩短，梯形的 45° 斜边需保留线宽和余量。对原本更短的斜边保留原下限。
3. 每次仅接受两根线的平行段都增加至少 0.01 mm，且各自的近距覆盖和两倍中心距内覆盖均不下降的改动。近距上限为设计中心距加 0.5 mil。原有线段与焊盘、过孔之间的接触逐项核对，同时检查异网净距、同网短接、边界、SI 和回流。
4. 当前只调整已有直线走线的折点，求解器需要至少一处已有匹配。单对最多 96 个可动顶点、160 处匹配。默认单轴位移上限 24 mil，每对最多 1000 次单纯形迭代。达到预算时保留已验收的改动。弧线、没有明确几何的焊盘和未支持的分支拓扑均不保证可用。
5. [通用命令](file:///E:/HomeProject/free-router/free_router/parallel_job.py)要求已布通的 pcb-flow 快照、编辑器规则、实际层高和冻结检查工具。它在试算目录完成检查、回读导出铜线、复测路径后才写出顶层结果。无可接受增量时返回 1，原输入保持不变。专用四层工程的孔径、铺铜及正反插验证由[专项流程](file:///E:/HomeProject/free-router/bench/parallel_trial.py)完成。

## 复跑

在仓库根目录的 PowerShell 中运行。写出结果需使用新目录，复验现有结果使用原输出目录和 `--verify`。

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
```

从空板自动完成联合布线、移件、回流修复和最终平行段优化。额外阶段只在回流目标全部满足后启动。无增益时保留已通过的上一阶段。本轮空板回放使用单轮收尾，下面的复跑命令指定四轮。空板回放的选择记录在 [selection.json](file:///E:/HomeProject/free-router/runs/parallel-20261213/cold/selection.json)。

```powershell
python -Bu -m bench.route_with_returns --fit-parallel --fit-passes 4 --work $fixture --source $source --layer-z $z --channels $channels --reference-gap 12.5 --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out "runs/replay-parallel-cold"
```

对一个已有快照运行。可重复指定 `--lock-net`。省略 `--channels` 时自动识别成对串联阻容。使用 `--reference-gap` 显式指定异组非地孔净距，单位为 mil。

```powershell
python -Bu -m free_router.cli fit-parallel --work runs/weave-20261213/cold12.5/joint --layer-z $z --channels $channels --reference-gap 12.5 --check-clearance $jar $prep --out runs/replay-parallel-workdir --passes 4
```

复验[已保存的通用命令结果](file:///E:/HomeProject/free-router/runs/parallel-20261213/rebuilt/report.json)，重新求解并逐字节核对结果和检查依据。

```powershell
python -Bu -m free_router.cli fit-parallel --work runs/parallel-20261213/cold/joint --layer-z $z --channels $channels --reference-gap 12.5 --check-clearance $jar $prep --out runs/parallel-20261213/rebuilt --passes 4 --verify
```

重建三板交互页。命令从各自的输入和导出走线复测，要求原来的冻结检查文件存在。

```powershell
$base = 'runs/parallel-20261213'
python -Bu -m bench.parallel_view --router $jar --prep $prep --layer-z $z --case VL822 runs/weave-20261213/cold12.5 "$base/vl4" --case "RC4 AIO" runs/feeds-20261213/rc-pipeline "$base/rc" --case H723 runs/feeds-20261213/h-pipeline "$base/h" --out "$base/replay.html"
python -B -m unittest discover -s tests -p test_parallel_fit.py
```
