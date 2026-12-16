# VL822 · 地孔与相邻差分线的联合局部重排

**最远回流从 73.9 mil 降到 60.9 mil，已优于线上版本的 61.3 mil。** 本轮先在 `fit-ground` 结果上拆掉 DP14 并重布：把 SI 回流上限收紧到 60 mil，路由器同时决定换层位置和补孔。随后 `fit-ground` 放宽新地孔的余量，带地孔余量下限的 `pareto-fit` 再做一次联合微调。最小地孔余量保持 1.692 mil，各差分对的长度差均未变化，三种冻结 Freerouting DRC 零违规、零未连，复跑结果一致。

## 一、结果

| 指标 | 线上读回 | 上轮最终 return80 | `fit-ground` 补孔版 | DP14 收紧重布并补孔 | **最终版** |
|---|---:|---:|---:|---:|---:|
| 过孔，均为 18/8 mil | 192 | 195 | 199 | 200 | 200 |
| 最小地孔余量，mil | −3.048 | 0.103 | 1.692 | 1.692 | **1.692** |
| 余量低于 3 mil 的地孔 | — | 9 | 2 | 3 | 3 |
| 低于 3 mil 的余量缺口合计，mil | — | 17.50 | 2.29 | 2.81 | 2.81 |
| 最远回流，mil | 61.3 | 79.3 | 73.9 | 60.9 | **60.9** |
| 26 处回流距离之和，mil | — | 1163.9 | 1106.4 | 1050.2 | **1047.3** |
| 差分线到无关过孔避空最小余量，mil | −2.900 | 3.472 | 3.472 | 3.472 | **3.472** |
| 点对点差分最大长度差，mm | — | 0.10226 | 0.10226 | 0.10226 | **0.10226** |
| 走线总长，mm | 1955.70 | 1953.83 | 1953.80 | 1953.87 | 1953.87 |

DP14 重布后的总长从 52.772 mm 增加到 52.837 mm。长度差保持 0.02621 mm，换层对称。DP14 共 4 处回流，从 73.9、66.7、57.0、55.0 mil 变为 56.1、55.9、52.8、29.6 mil。现在最远的回流在 DP19 的 $1N5458，为 60.9 mil。

新增的 1 个地孔由路由器放在 60 mil 回流半径内，起始余量为 2.162 mil。`fit-ground` 在不让回流超出 60 mil 的条件下，把它移到 2.479 mil。这个孔使余量低于 3 mil 的地孔增加一个，但仍高于全板最小值 1.692 mil。

最终版：[铜线](../runs/tighten-20261216/final/tracks.json)，SHA-256 为 `c855de2a676cb95db060248c306912619a3524e8fd1e88f0e2ad4a1685f0710a`；[验证记录](../runs/tighten-20261216/final/report.json)；[逐轮记录](../runs/tighten-20261216/report.json)。

## 二、做法

### 1. 种子地孔加拆线重布：本板无效

最初的思路是：对每处超长回流，找出只被差分线挡住的合法地孔位置，先放一个种子地孔，再拆掉挡路的差分对重布。3 处回流共找到 12 个候选位置，全部未能布通。

| 挡路的差分对 | 试验数 | 不放种子孔的对照 | 结论 |
|---|---:|---|---|
| DP17（SSRX0） | 6 | 单独拆掉后同样布不通 | 该对只能按整板顺序布出，这 6 次试验无法说明问题 |
| DP19 | 3 | 布通，与原线完全一致 | 种子孔恰好落在 DP19 分开走向两个过孔的位置，堵死了唯一通道 |
| DP14 与 DP19、DP19 与 DP20 | 3 | 均能布通 | 种子孔所在的位置正是这些差分对必经的通道 |

原因在于，能放下地孔的空位都在差分线必须经过的通道里，固定一个种子孔会挡住其中一对的唯一通道。

### 2. 收紧回流上限后拆掉重布：DP14 有效

换一个方向：拆掉拥有最远回流的那一对，把重布时的 `si_return_via_mil` 收紧到目标值，让路由器自己决定换层位置和补孔。

- DP14 在 60 mil 下 27 s 布通，最远回流从 73.9 mil 降到 60.9 mil。
- DP19 在 60 mil 下，即使放开 DP15 也布不通，因此停在 60.9 mil。
- 同时拆掉 DP14 和 DP19 也布不通，过程中路由器还放开了 DP17 和 DP15。

[bench/tighten_returns.py](../bench/tighten_returns.py) 把这一流程自动化，每一轮依次执行：

1. 按原验收限值找出最远的回流和拥有它的差分对；
2. 用 `withhold_pairs` 拆掉这对，把夹具的 `si_return_via_mil` 改为目标值，读写一律用 UTF-8；
3. 用 `route-pairs` 重布，过程中做冻结 DRC；
4. 生成验收副本：先检查重布结果的 floorplan 与输入的差异只在回流上限和 GND 扇出声明两项，再把整份 floorplan 换回输入的版本。这样后续检查都按原规则进行，地铜本身不受影响；
5. 只有最远回流缩短、且最小地孔余量不变小时，才保留这一轮；
6. 用 `fit-ground` 放宽余量并补孔，再用 `--verify` 复跑确认。

所有子进程都有超时。超时后按进程树结束，Java 路由器也会一并结束。本轮运行后没有残留进程。

### 3. 给 `pareto-fit` 增加地孔余量下限

原来的 `pareto-fit` 会同时移动差分线、信号过孔和地孔，但不考虑地孔余量。在补孔版上它把最远回流从 73.9 mil 改到 72.6 mil，同时把最小余量从 1.692 mil 拉低到 0.409 mil。

新增 `--margin-goal` 参数后，每个地孔的余量都不能低于“原余量与目标中较小的那个”。若违反下限的是本组移动过的地孔，就把它固定后重解，与原有的平面冲突处理方式相同；其他情况直接放弃这个候选。验证时会重新检查这条下限。最终版就是带这个下限对 DP14 做了一次联合微调：移动 4 个信号孔、2 个地孔和 34 段走线，回流总和再减少 2.9 mil。

### 4. `fit-ground` 增加余量缺口指标

新增的指标是低于目标余量的缺口合计。只把某个孔的余量从 2.16 mil 改善到 2.48 mil 时，原有的三项指标都不变；现在缺口减少也算作改善，并且缺口不允许增加。三份 `fit-ground` 结果已在 `runs/ground-fit-20261216/v2-*` 下按新格式重新生成，铜线与旧版逐字节一致。

## 三、仍未解决

- **DP19 的 $1N5458，60.9 mil**：收紧到 60 mil 后无法单独重布。要继续缩短，需要同时放开 DP17，或者调整周围器件的位置。
- **地孔 140，1.692 mil**：被 SMD 焊盘围住。**扇出孔 134，2.022 mil**：受原来的出线方向限制。
- **新地孔，2.479 mil**：处在 DP14 收紧后的回流半径内，移动空间有限。
- 以上都是离线结果。立创原生重铺铜、DRC、阻抗和眼图仍待验证。

## 四、复现

在项目根目录打开 PowerShell，环境变量同 [ground-fit.md](ground-fit.md)。输入为 `fit-ground` 补孔版，即 `runs/ground-fit-20261216/added`；v2-added 与它的铜线完全相同。

```powershell
$ErrorActionPreference = 'Stop'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar  = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$root = "runs/tighten-$(Get-Date -Format yyyyMMdd-HHmmss)"
$z = "$earlier/p4-3313-z.json"; $ch = 'runs/vl822-tool-limit-20261212/channels.json'

python -B -m bench.tighten_returns --work runs/ground-fit-20261216/added --target 60 --rounds 3 `
    --layer-z $z --channels $ch --check-clearance $jar $prep --out $root `
    --route-args --reference-gap 12.5 --octagonal-reference --via-size 18 8 --budget 120000 `
    --supply-array 4 --placement-limit 0 --relief-limit 5 --backtracks 0
if ($LASTEXITCODE -ne 0) { throw 'Tighten failed' }

$s = @('--work', "$root/r0-DP14-ground", '--layer-z', $z, '--channels', $ch, '--reference-gap', '12.5',
       '--plane-aware', '--margin-goal', '3', '--check-clearance', $jar, $prep, '--out', "$root/final")
python -B -m free_router pareto-fit @s
if ($LASTEXITCODE -ne 0) { throw 'Pareto fit failed' }
python -B -m free_router pareto-fit @s --verify
if ($LASTEXITCODE -ne 0) { throw 'Pareto replay failed' }
```
