# VL822 · 借用线上单层 DP14，过孔、地孔余量、回流三项同时达标

**三项数值目标第一次同时达到：过孔 186 个，少于线上的 192 个；最小地孔余量 3.022 mil，达到 3 mil 目标；最远回流 55.3 mil，短于线上的 61.3 mil。** 突破口来自逐网对比线上版本的过孔：线上的 DP14 全程走顶层，没有过孔，我们的 DP14 每条腿换两次层。

本轮做了四步：

1. 把线上 DP14 的铜线搬进当前板；
2. 删掉 7 个已经没用、或者挡路的地孔；
3. 让路由器在 56 mil 回流上限下重布 DP17；
4. 用改进后的 `fit-ground --prune` 精简地孔。

全过程只有 DP14、DP17 两对差分线改变，长度差都是 0。三种冻结 Freerouting DRC 均为零违规、零未连。`--verify` 复跑通过，整条流程重跑两次，铜线逐字节一致。

## 一、结果

| 指标 | 线上保存版 | 上一版（[DP19 轮](joint-returns.md)） | **本轮** |
|---|---:|---:|---:|
| 过孔，均为 18/8 mil | 192 | 201 | **186** |
| 其中信号孔 / 地孔 | 105 / 87 | 108 / 93 | **101 / 85** |
| 最小地孔余量，mil | −3.048 | 1.692 | **3.022** |
| 余量低于 3 mil 的地孔 | 12 个进入避空 | 2 | **0** |
| 最远回流，mil | 61.3 | 56.1 | **55.3** |
| 需检查回流的换层处 | 22 | 26 | **20** |
| 差分线到无关过孔避空最小余量，mil | −2.900 | 3.472 | **3.430** |
| 点对点差分最大长度差，mm | — | 0.10226 | **0.10226** |
| 走线总长，mm | 1955.70 | 1954.25 | **1939.68** |

回流总和不再与前几版比较，因为换层处从 26 个变为 20 个。现在最远的回流是 DP6 的 $1N5348，为 55.3 mil，其后依次是 $1N5351 53.1 mil、HSD3+ 52.0 mil。差分线到无关过孔的最小余量取在 DP14 与 VBUS_P4 过孔之间，为 3.430 mil，仍高于 3 mil。差分线到本对伴线过孔的 0.101 mil 是差分孔距的构造结果，与以前相同。

最终版：[铜线](../runs/dp14-planar-20261217/saved-donor/final/tracks.json)，SHA-256 为 `12289e4751e56a52e13ae54d0ce64fb95183afd4fac9507ce11b7184baa47f04`；[地孔精简与复跑记录](../runs/dp14-planar-20261217/saved-donor/final/report.json)；[搬线与重布记录](../runs/dp14-planar-20261217/saved-donor/report.json)。

### 改动明细

| 对象 | 改动 | 结果 |
|---|---|---|
| DP14（$1N5409/$1N5412，USB3 TX4 接 AC 电容一侧） | 换成线上铜线，全程顶层 | 4 个信号孔和 4 处换层取消；长度 52.837 → 52.979 mm，长度差 0.026 → 0 mm；TX4 通道长度差 0.00028 mm |
| DP17（SSRX0） | 由路由器重布 | 每条腿只换一次层，信号孔 4 → 2；长度 62.667 → 49.023 mm，长度差 0；两处回流均为 30.8 mil |
| $1N6372 | 一并重布 | 过孔 3 → 2 |
| 地孔 | 删 7 个（见下文），路由器为 DP17 补 1 个（余量 3.69 mil），精简删 2 个 | 93 → 85 |

## 二、发现

前几轮一直在“加地孔换回流”，过孔只增不减。这次把立创线上保存版（`runs/live-20261214/saved/work`）与当前版本逐网比较信号孔数：

| 网络 | 线上 | 当前 |
|---|---:|---:|
| $1N5409、$1N5412（DP14） | 0、0 | 2、2 |
| $1N6372、$1N6379 | 2、1 | 3、2 |
| USBPE3、LED3、LED4 | 各 2 | 各 1 |

多出的信号孔几乎全在 DP14。DP14 从 VL822 向西走到 CTX7/CTX8，DP17 从 VL822 向南走到 USB5，两对必然交叉。DP17 本来就要“顶层 → 底层 → 顶层”。在我们的版本里，DP17 在 y≈1536–1557 提前回到顶层，正好占住 DP14 的顶层走廊，DP14 只好下到底层绕过去。线上版本的 DP17 到 y≈1602 才回顶层，DP14 因此能全程留在顶层。上一版最远的两处回流（56.1、55.9 mil）都在 DP14 的换层处，只为 DP14 服务的地孔里还有那个无处可挪、余量 2.479 mil 的地孔 186。

## 三、做法

### 1. 搬入线上 DP14

[bench/transplant_pairs.py](../bench/transplant_pairs.py) 从供体工作目录复制指定差分对的铜线：

- 先核对这些网络的每个焊盘在两块板上的位置，偏差上限 0.15 mil。本板实测最大 0.1 mil，是元件表显示取整造成的，DSN 坐标完全相同；
- 供体过孔一律改成实测校准的 18/8 mil；
- 按坐标删除 `--drop` 列出的地孔；
- 列出仍与搬入铜线冲突的网络和地孔。

**DP17 不能照搬。** 在 9.1 mil 实测避空下，线上 DP17 有 6 段线边进入避空，离线小孔候选因此给它改用 15/7 mil 孔。把候选的 DP17 换回 18/8 mil 孔后，线边会进入本对伴线孔的避空，最深 2.9 mil，还与一个 VBUS_5V 过孔冲突。若把 VBUS_5V 也搬过来，又会牵连 PORT_ISET4、$1N5064 和 5 个地孔，越搬越多。所以只搬 DP14，DP17 交给路由器重布。

### 2. 删掉不再需要或挡路的地孔

| 地孔 | 原用途 | 处理理由 |
|---|---|---|
| (939.1, 1547.5)、(782.1, 1634.5) | 只服务 DP14 的换层 | DP14 已无换层；后者就是余量 2.479 mil 的薄弱孔 |
| (719.4, 1618.2) | 无 | 删除后回流总和不变；挡住线上 DP14 和 DP17 的通道 |
| (679.8, 1227.6)、(750.1, 1162.0) | DP19 旧的最近地孔 | DP19 轮补孔后已无回流依赖 |
| (723.2, 1162.0) | 一处回流的备选地孔 | 单独删除时最远回流不变，回流总和增加 17.1 mil；它也挡在 DP17 出 VL822 的通道上 |
| (675.3, 1532.4) | 只服务 DP17 旧的下方换层 | DP17 要重布；它也是 DP17 搜索中命中最多的障碍，达 14 762 次 |

**第一次重布时没有删后面 5 个，DP17 在 56 mil、60 mil 下都布不通。** 失败报告中，阻挡 DP17 的前几名几乎都是这些地孔。删掉后，同样的设置 3 分钟内布通。

### 3. 在 56 mil 上限下重布 DP17

放开 DP17 和 $1N6372，回流上限设为 56 mil，`route-pairs` 一次布通。DP17 改为只在靠近 VL822 的一端换一次层，换层孔在 (728.5, 1179.3) 和 (707.5, 1200.2)，长度短了 13.6 mm。路由器在 (698.9, 1170.7) 补 1 个地孔，两条腿的回流都是 30.8 mil。冻结 DRC 和整线宽实测避空复核都通过。

另外做了两组对照。再放开 USBPE3、USBPE4、USBOC4 时，各项指标与上面完全相同；把上限放宽到 70 mil 时，过孔多 3 个，最远回流为 SSRX0− 的 65.8 mil。可见收紧上限本身就在引导路由器选更好的走法。

### 4. `fit-ground --prune` 先删薄弱地孔

原来的精简每次删“对回流总和影响最小”的孤立地孔。在上一版上试算：按原顺序会先删掉 (744.4, 529.2)，之后余量最小（1.692 mil）的地孔 140 就删不掉了，结果停在 196 个过孔、最小余量 1.692 mil。现在 [fit_ground.py](../free_router/fit_ground.py) 的 `_prune` 先删余量低于目标的地孔，再按回流代价删其余的。同一块板得到 196 个过孔、最小余量 2.479 mil，两项都更好。在 return80 上重跑 pruned 变体，结果与原来完全相同。

本轮精简删掉地孔 140 和 (939.1, 1597.8)，最远回流保持 55.3 mil，最小余量从 1.692 mil 升到 3.022 mil。最后的 `pareto-fit` 在余量下限 3 mil 下找不到改进，因此不再微调。

### 精简能走多远

在上一版上，即使把回流上限放宽到线上的 61.3 mil，只删地孔最多也只能降到 195 个过孔。剩下的差距必须靠减少信号孔，也就是本轮的做法。

## 四、仍未完成

- **立创重铺铜加原生 DRC**：全部是离线结果，需要用真实铺铜轮廓复核 3.022 mil 的余量。这一步会写入立创工程，需要先确认。
- **阻抗和眼图**：没有做。DP17 变短，DP14 少了 4 个过孔，两者对信号都有利，但没有仿真数据。
- **本对伴线过孔的 0.101 mil 余量**：结构性的，可以考虑合并的椭圆避空，需要结合阻抗来定。
- **方法依赖供体**：DP14 的走法来自线上保存版。路由器本身还不能给单个差分对指定“不许换层”，以后可以给 `route-pairs` 加按对设置的过孔上限，或者在失败报告里自动比较供体走法。

## 五、复现

在项目根目录打开 PowerShell。输入是 DP19 轮的最终版，供体是立创线上保存版的读回 `runs/live-20261214/saved/work`，全部为 18/8 mil 孔。离线小孔候选 `runs/live-20261214/small` 中的 DP14 铜线与它逐段相同，用作供体结果也一样。

```powershell
$ErrorActionPreference = 'Stop'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar  = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$z = "$earlier/p4-3313-z.json"; $ch = 'runs/vl822-tool-limit-20261212/channels.json'
$root = "runs/dp14-planar-$(Get-Date -Format yyyyMMdd-HHmmss)"
$drop = '939.0625,1547.498', '782.1125,1634.497', '719.362,1618.2', '679.8,1227.62',
        '750.06,1162.02', '723.204,1161.99', '675.325,1532.44'

python -B -m bench.transplant_pairs --work runs/dp19-returns-20261216/final --donor runs/live-20261214/saved/work `
    --pairs DP14 --drop @drop --reroute-pairs DP17 --reroute-nets '$1N6372' --target 56 `
    --layer-z $z --channels $ch --check-clearance $jar $prep --timeout 1500 --out $root `
    --route-args --reference-gap 12.5 --octagonal-reference --via-size 18 8 --budget 120000 `
    --supply-array 4 --placement-limit 0 --relief-limit 5 --backtracks 0
if ($LASTEXITCODE -ne 0) { throw 'Transplant failed' }

$g = @('--work', "$root/accept", '--layer-z', $z, '--channels', $ch, '--reference-gap', '12.5',
       '--margin-goal', '3', '--prune', '--check-clearance', $jar, $prep, '--out', "$root/final")
python -B -m free_router fit-ground @g
if ($LASTEXITCODE -ne 0) { throw 'Ground fit failed' }
python -B -m free_router fit-ground @g --verify
if ($LASTEXITCODE -ne 0) { throw 'Ground fit replay failed' }
```

不带 `--reroute-*` 时，脚本只搬线并输出冲突清单，其中 `conflicting_stitches` 可直接填进 `--drop`。`--route-args` 必须放在最后。整个过程约 6 分钟。
