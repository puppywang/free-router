# VL822 · 地孔多目标优化 `fit-ground`

**新增 `fit-ground` 命令。它只调整地孔，同时优化三项指标：地孔离异网过孔避空的余量、最远回流距离和过孔数，任何一项都不允许变差。** 在 55 × 55 mm 六层 VL822 HUB 的最终离线版 return80 上，最小地孔余量从 0.103 mil 提高到 1.692 mil，约 16 倍。不足 3 mil 的地孔从 9 个降到 2 个。开启补孔后，最远回流距离从 79.3 mil 降到 73.9 mil。信号铜线和异网过孔全部保持原位，三种冻结 Freerouting DRC 均为零违规、零未连，复跑结果逐字节一致。

## 一、为什么改地孔

此前报告的“最小几何余量约 2.6 µm”混合了两类对象，本轮拆开测量。

| 对象 | 最小余量 | 说明 |
|---|---:|---|
| 差分线边缘到**本对伴线**过孔避空 | 0.101 mil | 构造约束本身：伴线孔中心距固定为 20.925 mil，余量取在下限。属于差分换层区，不是偶然的贴边 |
| 差分线边缘到**无关网络**过孔避空 | 3.472 mil | 无一处低于 3 mil |
| 地孔焊环到异网过孔避空 | 0.103 mil | **真实的薄弱点**：9 个地孔低于 3 mil，2 个低于 0.5 mil |

伴线余量若要放大，就得加大差分孔距，耦合会变差。常规做法是把一对差分孔做成合并的椭圆避空，这一项留给后续结合阻抗仿真再定。地孔焊环贴近异网避空时，立创重铺铜的圆弧离散和坐标取整可能切掉焊环上的一角，这一项才是本轮要解决的。

紧贴避空的 9 个地孔中，6 个是不连任何走线的孤立地孔，另外 3 个是从 GND 焊盘引出一段直线后打下的扇出孔。

## 二、算法

[fit_ground.py](../free_router/fit_ground.py) 分三个阶段，各阶段都要求整板满足下列硬约束：

- 实测避空：`plane_feedback.review` 中的中心线检查、整线宽检查和地孔余量检查全部通过；
- 新位置通过 `SpacingIndex` 与所有铜体和板框的间距检查，包括同网焊盘和走线，因此不会出现盘中孔；
- 焊环完整落在 DSN 平面壳内，不进入原窗口，并且与估算铺铜之间留有一格余量；钻孔间距和钻孔到焊盘的距离合规；
- SI 检查无告警，26 处换层的回流点集合不变。每处的回流距离不超过 `max(原值, 目标)`，全板最远回流不增加；
- 两层 GND 平面在 2 mil 和 1 mil 网格下都保持连通。

| 阶段 | 做法 | 对象 |
|---|---|---|
| 1. 放宽余量 | 每次处理当前余量最小的地孔。在半径 `--reach` 内的 0.5 mil 网格上，按位移从小到大逐个尝试能达到 `--margin-goal` 的位置；若没有位置能达标，就取余量最大的位置 | 孤立地孔 |
| 1'. 沿线滑动 | 只连一段直线的扇出孔，沿这段走线的方向移动，焊盘端固定，走线方向不变，只改长度 | 单臂扇出孔 |
| 2. 补回流孔 | 先在目标半径内找候选位置，再在“当前距离减 1 mil”的半径内找。逐个单独验证后，选超出目标总量下降最多的一个，然后重复 | 新增地孔，余量也须达到目标 |
| 3. 精简（可选） | 删除一个孤立地孔后，若所有约束仍然成立，就删去影响最小的那个，然后重复。本次任务新增或移动过的地孔不删 | 孤立地孔 |

最后汇总四项指标：最小余量、低于目标的个数、最远回流和过孔数。前三项都不能变差，并且至少要有一项改善，否则不输出结果。

独立审核 `review` 不复用优化过程中的中间状态，而是按记录的步骤从输入板重放：

- 结果必须与输出逐项相同。信号走线和异网过孔逐条比对，必须不变。
- 其他焊盘扇出孔不能移动。滑动后的走线必须保留原来的远端，并与原线共线。
- 新地孔必须使用实测规格 18/8 mil，并且不连走线。
- 重算实测避空、钻孔、地扇出、两档平面连通、SI 回流以及差分对的端到端路径和串联通道。审核中重算的四项指标必须与记录一致。

## 三、VL822 结果

输入为 [return80](../runs/feedback-20261214/return80)，即上一轮的最终离线铜线。三个变体都通过冻结 DRC 和 `--verify` 复跑。后来报告里增加了余量缺口指标，三份结果按新格式重新生成在 `runs/ground-fit-20261216/v2-*`，铜线与旧版逐字节一致。

| 指标 | 输入 return80 | `margin` 只放宽 | `added` 补孔 | `pruned` 补孔并精简 |
|---|---:|---:|---:|---:|
| 过孔，均为 18/8 mil | 195 | 195 | 199 | 197 |
| 最小地孔余量，mil | 0.103 | **1.692** | **1.692** | **1.692** |
| 余量低于 3 mil 的地孔 | 9 | 2 | 2 | 2 |
| 最远回流，mil | 79.3 | 79.3 | **73.9** | **73.9** |
| 26 处回流距离之和，mil | 1163.9 | 1184.7 | **1106.4** | 1164.7 |
| 差分线到无关过孔避空最小余量，mil | 3.472 | 3.472 | 3.472 | 3.472 |
| 冻结 DRC：原始导入、端点配准、铜体接触 | 0 | 0 | 0 | 0 |

- **margin**：移动 6 个孤立地孔，滑动 3 个扇出孔，最大位移约 6 mil，扇出线长度改变 1.5 至 4 mil。
- **added**：在 margin 的基础上新增 4 个地孔，这些孔的余量为 5.7 至 29.9 mil。$1N5351 的回流距离从 79.3 mil 降到 35.6 mil，$1N5458 从 77.0 mil 降到 60.9 mil。最远回流改由 $1N5412 的 73.9 mil 决定。
- **pruned**：在 added 的基础上删去 2 个孤立地孔，过孔数净增 2 个。回流总和回到与输入基本相同的水平。

建议采用 **added**。回流相对输入全面变短，代价是增加 4 个过孔。若更看重过孔数，可以选 pruned。

### 尚未达到的部分

- **地孔 140**（余量 1.692 mil）四周被 SMD 焊盘和走线围住，16 mil 半径内能达到 3 mil 的 1413 个位置都会与铜体冲突。**扇出孔 134**（2.022 mil）沿原线方向最多只能改善到这个程度。要继续放大这两处，需要同时挪动相邻的信号线。
- **60 mil 回流目标**：$1N5412（73.9 mil）、$1N5409（66.7 mil）和 $1N5458（60.9 mil）的换层点 60 mil 内没有合法地孔位置，只靠地孔无法达标，需要同时重排该区域的信号线。
- 以上数据均为离线结果。立创原生重铺铜、DRC、阻抗和眼图仍待验证。

后续的联合局部重排把最远回流进一步降到 56.1 mil，见 [joint-returns.md](joint-returns.md)。再往后，搬入线上的单层 DP14 并精简地孔，使过孔、余量、回流三项同时达标，见 [pair-transplant.md](pair-transplant.md)。

## 四、复现

在项目根目录打开 PowerShell，复用 [plane-feedback.md](plane-feedback.md) 中的引擎设置。每个结果目录须使用新名称。

```powershell
$ErrorActionPreference = 'Stop'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar  = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$root = "runs/ground-fit-$(Get-Date -Format yyyyMMdd-HHmmss)"
$settings = @('--work', 'runs/feedback-20261214/return80', '--layer-z', "$earlier/p4-3313-z.json",
              '--channels', 'runs/vl822-tool-limit-20261212/channels.json', '--reference-gap', '12.5',
              '--margin-goal', '3', '--target-mil', '60', '--max-add', '6',
              '--check-clearance', $jar, $prep, '--out', "$root/added")
python -B -m free_router fit-ground @settings
if ($LASTEXITCODE -ne 0) { throw 'Ground fit failed' }
python -B -m free_router fit-ground @settings --verify
if ($LASTEXITCODE -ne 0) { throw 'Ground fit replay failed' }
```

去掉 `--target-mil` 即只放宽余量。加上 `--prune` 会同时精简地孔。`--reach` 控制最大位移，默认 16 mil。输入必须是带整线宽实测避空校准的布线工作目录，即由 `route-pairs --plane-source … --plane-full-width` 产生的目录。
