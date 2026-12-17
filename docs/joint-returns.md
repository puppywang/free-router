# VL822 · 地孔与相邻差分线的联合局部重排

> 后续：[pair-transplant.md](pair-transplant.md) 改用线上的单层 DP14 并重布 DP17。过孔降到 186 个，最小地孔余量 3.022 mil，最远回流 55.3 mil，三项同时达标。

**最远回流已从 73.9 mil 降到 56.1 mil，比线上版本的 61.3 mil 短 5.2 mil。** 分两轮完成：

1. **DP14 轮（12-16）**：拆掉 DP14，把 SI 回流上限收紧到 60 mil 后重布，由路由器同时决定换层位置和补孔。最远回流降到 60.9 mil，剩下的瓶颈是 DP19。
2. **DP19 轮（12-17）**：DP19 单独重布不通。根据失败报告里的阻挡统计，`tighten_returns` 自动把相邻的 DP20（HSD0）和低速使能线 USBPE4 一起放开。路由器把 DP20 的换层孔对东移 8 mil，再给 USBPE4 绕一小段，空出位置补 1 个地孔。DP19 两处回流从 60.9、55.2 mil 降到 49.1、46.6 mil，**DP19 自身铜线一根未动**。

DP19 轮中各差分对的长度和长度差都不变。DP14 轮只让 DP14 加长了 0.065 mm。两轮下来，全板点对点最大长度差保持 0.10226 mm，最小地孔余量保持 1.692 mil。三种冻结 Freerouting DRC 都是零违规、零未连，`--verify` 复跑结果一致。

## 一、结果

| 指标 | 线上读回 | 上轮最终 return80 | `fit-ground` 补孔版 | DP14 轮 | **DP19 轮（最终版）** |
|---|---:|---:|---:|---:|---:|
| 过孔，均为 18/8 mil | 192 | 195 | 199 | 200 | 201 |
| 最小地孔余量，mil | −3.048 | 0.103 | 1.692 | 1.692 | **1.692** |
| 余量低于 3 mil 的地孔 | — | 9 | 2 | 3 | **2** |
| 低于 3 mil 的余量缺口合计，mil | — | 17.50 | 2.29 | 2.81 | **1.83** |
| 最远回流，mil | 61.3 | 79.3 | 73.9 | 60.9 | **56.1** |
| 26 处回流距离之和，mil | — | 1163.9 | 1106.4 | 1047.3 | **1038.6** |
| 差分线到无关过孔避空最小余量，mil | −2.900 | 3.472 | 3.472 | 3.472 | **3.472** |
| 点对点差分最大长度差，mm | — | 0.10226 | 0.10226 | 0.10226 | **0.10226** |
| 走线总长，mm | 1955.70 | 1953.83 | 1953.80 | 1953.87 | 1954.25 |

**DP19 轮**的改动只在 DP19 换层区附近：

| 对象 | 改动 | 影响 |
|---|---|---|
| DP19（$1N5458/$1N5455） | 无 | 回流 60.9 → 49.1 mil，55.2 → 46.6 mil；长度 34.527 mm、长度差 0 均不变 |
| DP20（HSD0，USB2 高速） | 靠 VL822 一端的换层孔对整体东移 8 mil，每条腿替换 4 段线 | 长度 73.512 mm 不变；表层和贯穿两条分支的长度差仍为 0.219、0.915 mm，限值 1.27 mm。回流 HSD0+ 46.8 → 51.5 mil、HSD0− 29.1 → 36.2 mil，均低于新的全板最大值 |
| USBPE4（端口电源使能，低速） | 在 Inner2 上局部绕开，过孔不变 | 长度 19.33 → 19.71 mm |
| USBOC4（过流检测，低速） | 一同放开，重布后与原线完全相同 | 无 |
| 新地孔 | (785.3, 1255.9) | 余量 19.5 mil |
| 扇出孔 134（792.4, 1115.7） | 无 | HSD0− 的孔移走后，余量从 2.022 mil 变为 9.098 mil |

`pareto-fit` 随后带余量下限再微调一次。它把 DP14 的 3 个信号孔和 1 个地孔各移动不超过 5 mil，回流总和从 1038.7 mil 降到 1038.6 mil。现在最远的回流是 DP14 的 $1N5412，为 56.1 mil；其后依次是 $1N5409 55.9 mil、DP6 的 $1N5348 55.3 mil。

最终版：[铜线](../runs/dp19-returns-20261216/final/tracks.json)，SHA-256 为 `fa17d2f3bd42263d57131bffaabbaee13b2e479da65cb01e8d04f68261be1954`；[验证记录](../runs/dp19-returns-20261216/final/report.json)；[逐轮记录](../runs/dp19-returns-20261216/tighten/report.json)。

DP14 轮的结果：DP14 重布并由 `fit-ground` 放宽新地孔后，回流总和为 1050.2 mil；`pareto-fit` 微调后为 1047.3 mil。DP14 的总长从 52.772 mm 增加到 52.837 mm，长度差保持 0.02621 mm，换层对称。它的 4 处回流从 73.9、66.7、57.0、55.0 mil 变为 56.1、55.9、52.8、29.6 mil。新增地孔的起始余量为 2.162 mil，`fit-ground` 在不让回流超过 60 mil 的条件下把它移到 2.479 mil。[铜线](../runs/tighten-20261216/final/tracks.json)的 SHA-256 为 `c855de2a676cb95db060248c306912619a3524e8fd1e88f0e2ad4a1685f0710a`，另有[逐轮记录](../runs/tighten-20261216/report.json)。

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

### 5. 按失败报告放开相邻差分对和低速线：DP19 有效

DP19 两个换层孔周围 61 mil 内没有任何合法的地孔位置。去掉 USBPE4 再扫描一遍，结果仍然一样：DP19 底层两条线之间、到 HSD0 底层线之间的空隙，都容纳不下 18 mil 地孔加 6.05 mil 间距。因此必须挪动相邻的铜。

`route-pairs` 失败时会在报告里记录每次搜索的阻挡对象及命中次数。DP19 单独重布失败的报告中，阻挡最多的依次是 SSRX0−（DP17，1341 次）、HSD0+（DP20，758 次）、晶振焊盘 X1.1 和 HSD0−。`route-pairs` 自带的放开机制只放开了 DP15，对这里没有帮助。

`tighten_returns` 现在会读这份报告，自动生成放开方案：

1. 把阻挡统计中的网络映射到差分对，按命中次数合计排序，排除本对；
2. 单端网络只有同时出现在阻挡统计和 `--movable-nets` 白名单中时才会放开，晶振 USS_XI/USS_XO 这类网络因此不会被挪动；
3. 依次尝试“本对加白名单网络”，再尝试“本对加第 1、2、3 个阻挡对”（数量由 `--neighbours` 控制）；
4. 一旦某个方案让最远回流变短，且最小地孔余量不变小，就采用它。另外，任何一对被放开的差分对长度增加超过 `--max-growth-mm`（默认 1 mm）时，这个方案直接作废。

DP19 轮的实际尝试过程如下，目标均为 56 mil：

| 放开对象 | 结果 |
|---|---|
| DP19 | 布不通，阻挡统计如上 |
| DP19 + USBPE4、USBOC4 | 布不通 |
| DP19 + DP17 + 低速线 | 布不通 |
| **DP19 + DP20 + 低速线** | **布通，最远回流降到 56.1 mil，采用** |
| 第 2 轮：DP14 + DP20 + 低速线 | 布通，最远回流降到 55.3 mil。但 DP20 加长 6.35 mm，DP14 加长 2.24 mm，并多出 3 个过孔，因增长超限作废 |
| 第 2 轮：DP14 + DP11 + 低速线 | 布不通，流程停止 |

人工对照试验：

- DP19 + DP20 不放开 USBPE4 时布不通，说明这条低速线是必须的；
- 回流上限设为 60 mil 和 56 mil 时得到完全相同的铜线；
- 设为 50 mil 时，路由器先后放开 DP14、DP11，717 s 后仍布不通。

自动流程连跑两次，第 1 轮的铜线逐字节相同。

## 三、仍未解决

- **最远回流 56.1 mil**：现在由 DP14 的 $1N5412 决定。它与 $1N5409 的 55.9 mil、DP6 的 $1N5348 的 55.3 mil 很接近，要继续降低需要同时处理这三处。DP14 在 56 mil 下只能连同 DP20 布通，但两对都会明显加长，已被增长限制排除。
- **地孔 140，1.692 mil**：被 SMD 焊盘围住。
- **DP14 轮新增的地孔，2.479 mil**：处在 DP14 收紧后的回流半径内，移动空间有限。
- **DP20 回流变长**：HSD0+ 从 46.8 mil 变为 51.5 mil，HSD0− 从 29.1 mil 变为 36.2 mil。它们仍低于全板最大值，HSD0 又是 USB2 480 Mbps，影响小于 USB3 对。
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

以上命令复现 DP14 轮，旧版脚本在第 2 轮 DP19 处停止。当前脚本默认 `--neighbours 3`，若只想复现 DP14 轮，加 `--neighbours 0`。

DP19 轮的输入是 DP14 轮的最终版。沿用上面的变量：

```powershell
$root = "runs/dp19-returns-$(Get-Date -Format yyyyMMdd-HHmmss)"
$slow = 1..4 | ForEach-Object { "USBPE$_"; "USBOC$_" }
python -B -m bench.tighten_returns --work runs/tighten-20261216/final --target 56 --rounds 2 --timeout 1500 `
    --neighbours 3 --movable-nets @slow `
    --layer-z $z --channels $ch --check-clearance $jar $prep --out "$root/tighten" `
    --route-args --reference-gap 12.5 --octagonal-reference --via-size 18 8 --budget 120000 `
    --supply-array 4 --placement-limit 0 --relief-limit 5 --backtracks 0
if ($LASTEXITCODE -ne 0) { throw 'Tighten failed' }

$r = (Get-Content "$root/tighten/report.json" -Raw -Encoding utf8 | ConvertFrom-Json).result
$s = @('--work', $r, '--layer-z', $z, '--channels', $ch, '--reference-gap', '12.5',
       '--plane-aware', '--margin-goal', '3', '--check-clearance', $jar, $prep, '--out', "$root/final")
python -B -m free_router pareto-fit @s
if ($LASTEXITCODE -ne 0) { throw 'Pareto fit failed' }
python -B -m free_router pareto-fit @s --verify
if ($LASTEXITCODE -ne 0) { throw 'Pareto replay failed' }
```

`--route-args` 会吞掉其后的所有参数，因此必须放在最后。整个过程约 30 分钟，大部分时间花在第 2 轮那些布不通的尝试上。
